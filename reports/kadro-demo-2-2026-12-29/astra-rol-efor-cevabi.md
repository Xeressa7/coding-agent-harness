# Openhood Model Advise — Bağımsız değerlendirme

**Genel hükmüm: Öneri tamamen kötü değil; fakat önerinin gerekçelendirilmesi zayıf, effort seçimleri denetimsiz, kadro optimizasyonu ise eksik.** Kullanıcının eleştirisini büyük ölçüde haklı buluyorum.

Asıl problem GLM'nin yanlış modeller seçmesinden çok, sistemin iyi bir önerinin ne olduğunu yeterince tanımlamaması.

## 1. Gerekçe metinleri: Tek tek inceleme

### Lider — GLM-5.3 🟡

- Modelin açıklaması liderlik rolünü destekliyor. Seçim makul.
- “En yetenekli model olarak gösterilen” ifadesi, kaynak açıklamada bulunsa bile prompt'un üstünlük sıfatlarından kaçınma kuralına aykırı.
- Astra'nın 76x tüketimi geçerli bir dezavantaj; ancak tek başına Plus kotasının yetmeyeceğini göstermez.
- GLM'nin aynı zamanda denetçi olacağı hesaba katılmamış. Aynı modelin toplam yükü %10 değil, %20.
- Önerenin kendisini seçmesi açıklanmıyor.
- Yedek gerekçesindeki “tüktüğü” yazım hatası. Ayrıca 1x tüketim, uzun süre dayanacağının garantisi değil.

**Daha iyi gerekçe:**

> GLM 5.3'ün uzun soluklu kodlama ve karmaşık proje yönetimi açıklaması liderlik rolüyle örtüşüyor; aylık 83 görev tahmini, liderin beklenen yükünün üzerinde. GPT 6.3 Astra alternatifti ancak Plus kotası okunamadığı ve göreli tüketimi 76x olduğu için daha öngörülebilir seçeneği tercih ettim.

### İşçi — Muse Ember 1.1 🟢

Beş gerekçenin en sağlamı.

- Yüksek hacimli çalışma, araç çağrıları ve kodlama alt görevleri doğrudan rolle ilişkili.
- 450 görev/ay önemli avantaj.
- Ancak “kodun yarısını yazacak” yanlış: Rolün toplam iş yükünün yarısını üstlenmesiyle kodun yarısını yazması aynı şey değil.
- HY4 Flash yerine kodlama açıklaması daha güçlü GLM-5.3 Flash da karşılaştırılmalıydı.

**Daha iyi gerekçe:**

> Muse Ember, yüksek hacimli araç kullanımı ve kodlama alt görevleri için tanımlanıyor; aylık 450 görev tahmini yoğun işçi rolüne uygun. GLM 5.3 Flash da kodlama odaklı ancak tahmini kapasitesi 223 görevle daha düşük.

### Araştırmacı — SubQ Savant 1.5 🟠

**Kullanıcının itirazı burada özellikle yerinde.**

4M context gerçek bir avantajdır; fakat araştırma kalitesinin doğrudan ölçüsü değildir.

- Context kapasitesi ≠ bilgiyi doğru bulma.
- Context kapasitesi ≠ depo mimarisini anlama.
- Context kapasitesi ≠ başarılı araç kullanımı.
- Context kapasitesi ≠ uzun girdide dikkat ve doğruluk.

Repo araştırmasının önemli kısmı arama, ilgili dosyaları ayıklama, çağrı zincirlerini takip etme ve bulguları özetlemedir. İyi bir araştırmacının bütün depoyu context'e doldurması gerekmeyebilir.

Üstelik rakiplerin zaten 1M context'i var. Bu kapasitenin yetersiz olduğuna dair kanıt sunulmuyor.

“Depoyu taramaya en uygun” sonucu dolayısıyla desteklenmiyor.

**Daha iyi gerekçe:**

> SubQ Savant'ın 4M context kapasitesi, çok sayıda dosyanın birlikte incelenmesi gerektiğinde avantaj sağlayabilir. DeepSeek V4.1 Flash daha yüksek aylık kapasite sunuyor; ancak geniş bağlam gerektiren araştırmalarda SubQ'nun ek kapasitesini tercih ettim.

Bu gerekçe ancak geniş bağlam ihtiyacı gerçekten varsa güçlüdür.

### Tasarımcı — GPT-6.1 Terra 🔴

En açık prompt ihlali burada.

- “Plus planındaki sınır yetecektir” denemez. Kota bilinmiyor.
- “Görsel anlamada üstün” iddiası aday açıklamasıyla doğrulanmalı.
- Qwen 3.7 Plus'ın açıklamasında açıkça **visual analysis** var. Adayı planlama ağırlıklı göstererek elemek haksız.
- Qwen 3.8 Flash'ın doğrudan görsel muhakeme açıklaması ve 126 görevlik kapasitesi neden değerlendirilmemiş?

**Daha iyi gerekçe:**

> Terra görüntü girdisini destekliyor ve düşük hacimli tasarımcı rolünde değerlendirilebilir; ancak Plus kotasının yeterliliği doğrulanamıyor. Qwen 3.8 Flash görsel muhakeme odaklı açıklaması ve bilinen aylık kapasitesiyle daha öngörülebilir bir alternatif.

Mevcut verilerle ben Qwen'i öne koyardım.

### Denetçi — GLM-5.3 🔴

- İşçiden farklı aile şartını karşılıyor.
- Ancak liderle birebir aynı model. Liderin verdiği mimari kararları, olası kod değişikliklerini ve yanlış varsayımlarını bağımsız değerlendirme avantajı azalıyor.
- “Başka üretici” ile “başka model ailesi” aynı kriter değil.
- Üretici bilgileri aday verisinde yoksa gerekçeye eklenmemeli.
- Sol'un 19x tüketimi risk göstergesi; kota yetersizliğinin kanıtı değil.

**Daha iyi gerekçe:**

> GLM 5.3 karmaşık kodlama görevleri için tanımlanıyor ve işçiden farklı bir model ailesinde. GPT 6.2 Sol'un Plus tüketimi 19x; ancak GLM'nin liderle aynı model olması bağımsız inceleme açısından dezavantaj oluşturuyor.

Bu dezavantajı gördükten sonra tercihi değiştirirdim.

## 2. Model dağılımı

Önerinin temel kusuru **rolleri ayrı ayrı optimize edip kadroyu bütün olarak optimize etmemesi.**

- Lider ve denetçinin aynı olması mevcut kurallara uygun, fakat bağımsızlık bakımından zayıf.
- Reviewer, özellikle kod yazabilen liderden ve işçiden farklı ailede olmalı.
- GPT modellerinin yalnızca tasarımcıda bulunması kendi başına sorun değil. Sağlayıcı çeşitliliği amaç değil, araçtır.
- Plus kotasının bilinmemesi GPT'lerin sistematik biçimde elenmesini de haklı çıkarmaz.
- Önerenin kendisini seçmesi yasaklanmamalı; ancak açıklanmalı ve alternatiflerle aynı ölçütlerde değerlendirilmelidir. İki benzer öneri, tek başına self-selection bias kanıtı değildir.

### Benim örnek kadrom

Tek bütüncül Go bug fix + test + inceleme senaryosu için, verilen bilgilerle:

| Rol | Model | Effort | Tercih nedeni |
|---|---|---|---|
| Lider | GLM-5.3 | high | Karmaşık proje yönetimi, koordinasyon |
| İşçi | Muse Ember 1.1 | null | Kodlama alt görevleri, yüksek kapasite |
| Araştırmacı | HY4 Flash | null | Rutin depo taraması, 1M context, yüksek kapasite |
| Tasarımcı | Qwen 3.8 Flash | null | Görsel muhakeme; ihtiyaç yoksa çağrılmaz |
| Denetçi | DeepSeek V4.1 Flash | null | Lider ve işçiden bağımsız aile, uzun soluklu ajan görevleri |

**Alternatifler:** Büyük ölçekli depo analizinde SubQ; Plus kullanım riski kabul edildiğinde GPT Sol denetçi adayı olarak değerlendirilebilir.

Bu bir performans benchmark'ı değil. Verilen metadata üzerinden savunulabilir, kapasite odaklı bir başlangıç kadrosu.

## 3. Effort dağılımı

**high/high/low/medium/high dağılımı sezgisel olarak anlaşılabilir ama mevcut mekanizmayla teknik olarak savunulamaz.**

En ciddi sorun, desteklendiği doğrulanmayan effort değerlerinin üretilmesi.

Önerdiğim politika:

| Rol | Normal görev | Karmaşık/riskli görev |
|---|---|---|
| Lider | medium | high |
| İşçi | medium | high |
| Araştırmacı | low | medium/high |
| Tasarımcı | medium | high |
| Denetçi | medium | high |

Bunlar **hedef seviyeler**, doğrudan API parametreleri değil.

- Desteklenen effort listesi boşsa `null`.
- Desteklenmeyen değer uydurulmasın.
- Kullanıcı tercihi otomatik politikadan öncelikli olsun.
- Araştırma her zaman düşük eforlu değildir. Kök neden analizi ciddi muhakeme gerektirebilir.
- Tek Go bug fix örneğinde hedefim lider high, işçi high, araştırmacı medium, denetçi high; tasarımcı pasif.

**Effort'u model değil, doğrulanmış yeteneklere dayanan uygulama politikası belirlemeli.**

## 4. Kurallar ve mimari: Öncelik sırası

### P0 — Doğruluk ve geçerlilik

1. **Effort doğrulaması:** Boş listenin desteklenmiyor mu, metadata eksik mi olduğunu ayırın. Doğrulanmamış değerleri reddedin.
2. **Kota belirsizliği:** `tasks_per_month: null` iken yeterlilik garantisi veren gerekçeleri engelleyin.
3. **Reviewer bağımsızlığı:** Lider ve işçi ailelerinden farklı olmasını kod seviyesinde uygulayın. Aday kalmazsa açık uyarılı istisna üretin.
4. **Kural çelişkisi:** “Only NOT FOR forbids” ifadesini diğer zorunlu kurallarla uyumlu hale getirin.

### P1 — Öneri kalitesi

5. **Ortak kota hesabı:** Aynı modeli ve aynı plan havuzunu kullanan rollerin tüketimini birlikte değerlendirin. Aylık kapasiteyi kalan dönem kapasitesiyle karıştırmayın.
6. **Relative cost:** 76x/19x/1x değerlerini göreli tüketim olarak kullanın; mutlak görev kapasitesine dönüştürmeyin.
7. **Yapılandırılmış gerekçe:** Modelden önce şu alanları isteyin:
   - Seçimi destekleyen aday verisi
   - Rolle bağlantısı
   - En güçlü alternatif
   - Alternatifin somut dezavantajı
   - Belirsizlikler ve ödünleşimler
8. **Self-selection:** Öneren modelin seçildiği rolleri görünür kılın; otomatik üstünlük veya ceza vermeyin.

### P2 — Gerçek optimizasyon

9. Görev türüne göre kadro ve effort uyarlaması ekleyin.
10. Gerçek başarı, test geçişi, incelemede bulunan hata, gecikme ve tüketim verilerini ölçün. Pazarlama açıklamalarına bağımlılığı azaltın.

## 5. Son karar

| Boyut | Değerlendirmem |
|---|---:|
| Gerekçe doğruluğu | 4/10 |
| Model-rol uyumu | 6/10 |
| Kadro bağımsızlığı | 4/10 |
| Kota muhakemesi | 4/10 |
| Effort güvenilirliği | 2/10 |

Kullanıcı SubQ'nun kesinlikle yanlış seçim olduğunu veya GPT modellerinin mutlaka daha fazla rol alması gerektiğini düşünüyorsa katılmıyorum. Bunu gösterecek performans verisi yok.

Ancak temel eleştirisi haklı: **Sistem şu anda iyi bir kadro seçtiğini kanıtlamaktan çok, seçtiği kadroya ikna edici görünen gerekçeler üretiyor.** Öncelikle bu ayrımı ortadan kaldırmalısınız.
