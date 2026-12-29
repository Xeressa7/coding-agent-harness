# Genel hüküm

**`cfb10e7` değerli bir mühendislik başlangıcı, fakat henüz güvenilir bir ürün doğrulaması değil.** İki ayrı başarıyı, gerçekte kanıtladıklarından daha büyük gösteriyorsunuz:

- Senaryo laboratuvarı, belirli girdiler altında kadro kurallarının işletilebildiğini gösteriyor. Gerçek ürünün iyi kadro önerdiğini göstermiyor.
- Lider fallback'i, belirli bir hata sınıfında çalışan ajanın model değiştirebildiğini gösteriyor. Bunun maliyet, veri paylaşımı ve görev bütünlüğü açısından güvenli olduğunu göstermiyor.

En ciddi problem, testlerin eksik olmasından ziyade **test edilen şey ile kullanıcıya sunulan iddianın farklı olması.**

Benim değerlendirmem:

| Alan | Hüküm |
|---|---|
| Senaryo laboratuvarı mimarisi | Doğru yönde |
| Senaryoların gerçekçiliği | Zayıf |
| Kadro önerilerinin kalitesi | Kanıtlanmamış |
| Gerçek plan seçeneklerinin artırılması | Karşılanmamış |
| Lider fallback mekanizması | İyi çekirdek tasarım |
| Fallback'in operasyonel güvenliği | Yetersiz |
| Üretime hazır olma | Hayır |

Değerlendirmem paylaştığınız teknik açıklama, sonuçlar ve belirtilen kod davranışlarına dayanıyor. Commit'i doğrudan inceleyip testleri çalıştırmadığım için kod seviyesinde doğrulanmamış riskleri kesinleşmiş hata olarak sunmuyorum.

# Kanıtla değerlendirme (senaryo lab / fallback)

## 1. Senaryo laboratuvarı

### Sentetik skorlarla gerçek model kimliklerini birleştirmek ciddi bir metodoloji hatası

Sentetik veri kullanmanız yanlış değil. Sentetik veriyi gerçek modellerin karşılaştırması gibi okunabilecek biçimde sunmanız yanlış.

Verdiğiniz örneklerde:

| Model profili | Sentetik AA | Cache AA | Fark |
|---|---:|---:|---:|
| Astra | 83 | 61 | +22 |
| Luna | 52 | 24 | +28 |
| Flash | 68 | 40 | +28 |

Üstelik diğer benchmark'lardaki sapmalar aynı oranda değil. Dolayısıyla yalnızca mutlak skorları değil, **modellerin birbirlerine göre avantajlarını, coverage diskontunun etkisini ve maliyet/yetenek dengesini de değiştiriyorsunuz.**

Raporun başına “sentetik” yazmak bilimsel dürüstlük açısından gerekli, ancak ürün değerlendirmesi açısından yeterli değil.

Laboratuvarı üç moda ayırın:

- **Snapshot:** Bilinen modellerin versiyonlanmış gerçek scorecard, benchmark ve fiyat cache'i.
- **Synthetic:** Gerçek model kimliği taşımayan, kontrollü yetenek ve maliyet arketipleri.
- **Hybrid:** Gerçek model snapshot'ı ile varsayımsal abonelik, kota ve kullanım durumlarının birleşimi.

Kullanıcının istediği deney için varsayılan mod **hybrid** olmalı. Gerçek cache'i de mutlak gerçek kabul etmeyin; kaynak, tarih, eksik ölçüm ve güven düzeyini gösterin.

### 16/16 PASS neden zayıf bir başarı ölçütü?

Çünkü referans seçiciniz ile doğrulayıcınız aynı ürün varsayımlarını paylaşabiliyor.

Bir sıralayıcı aday üretiyor, kendi kurallarınız bu adayı kabul ediyor. Bu, sistem içi tutarlılık testi olarak değerlidir; bağımsız kalite değerlendirmesi değildir.

Özellikle `both-held` senaryosunda boş cevabın PASS olması açıklayıcı. Bu davranış doğru olabilir: kullanılabilir sağlayıcı yoksa kadro uydurulmamalıdır. Ancak aynı PASS etiketi, başarılı kadro oluşturma ile kadro oluşturulamamasını birbirinden ayıramıyor.

Rapor en az dört ayrı sonuç üretmeli:

- `VALID`: Çıktı sözleşmeye uygun.
- `FEASIBLE`: Gerekli işi gerçekleştirebilecek kadro mevcut.
- `DEGRADED`: Kadro mevcut fakat belirli güvenceler sağlanamıyor.
- `QUALITY`: Bağımsız değerlendirmeye göre tercih edilebilirlik.

Ayrıca bilerek yanlış lider, bağımlı denetçi, aşırı pahalı effort ve kullanılamayan sağlayıcı içeren negatif kontroller çalıştırılmalı. Bir doğrulayıcının değeri, reddettiği yanlış cevaplarla da ölçülür.

### Hangi kadrolar gerçekten problemli?

| Senaryo | Eleştiri |
|---|---|
| `plus+claude-api` | Üç rolün aynı modelde toplanması ekonomik olabilir; ancak uzmanlaşmanın neden değersiz kaldığı açıklanmıyor. |
| `pro200-claude-api` | Daha yüksek abonelik kapasitesi sonucu değiştirmiyor. Plan bilgisinin karar üzerinde gerçekten etkili olup olmadığı belirsiz. |
| `single-chatgpt-plus` | Dört rolün aynı model olması bağımsız denetim sunmaz. Normal kadro olarak raporlanmamalı. |
| `goat+plus` | Designer ve reviewer aynı. Tasarım çıktısı denetleniyorsa bağımsızlık doğrudan zayıflıyor. |
| `claude-api+local-ollama` | Kısmi benchmark'lı yerel denetçi, güçlü işçinin hatalarını yakalayabilecek mi? Bağımsızlık tek başına yeterli değil. |
| `pro200-leader-exhausted-fallback` | Tüm rollerin tek modele çökmesi hizmet sürekliliğini sağlar; kadro bütünlüğünü sağlamaz. |

Burada her tekrarın kötü olduğunu söylemiyorum. **Çeşitlilik amaç değil, hata korelasyonunu ve kapasite riskini azaltan bir araçtır.**

Tek sağlayıcıda aynı modelin birden fazla rol üstlenmesi makul olabilir. Ancak bağımsız denetçi bulunamadığında sistem bunu açıkça bildirmeli. Ayrı prompt veya ayrı oturum, model bağımsızlığıyla eşdeğer değildir.

Bu örneklerden gerçek ürün seçicisinin başarısız olduğu sonucuna da ulaşamayız. Sorunun sentetik veriden mi, referans sıralayıcıdan mı, yoksa `check` içindeki gevşek kurallardan mı kaynaklandığını anlamak için aynı senaryoyu bu bileşenleri tek tek değiştirerek çalıştırmanız gerekiyor.

### Effort politikasının sorunu

Pahalı modellerde medium, ucuz modellerde high kullanmak başlangıç politikası olabilir. Fakat bu durumda sisteminiz esasen **rol bazlı değil, fiyat bandı bazlı effort** seçiyor.

Kritik bir denetim ile rutin bir işçinin aynı effort'u alması otomatik olarak yanlış değildir; fakat gerekçesi olmalıdır.

Effort şu girdilerin birleşiminden hesaplanmalı:

- Görevin karmaşıklığı ve hata maliyeti.
- Rolün karar üzerindeki etkisi.
- Modelin desteklediği effort seviyeleri.
- Ek effort'un tahmini maliyeti ve beklenen faydası.
- Kalan abonelik kapasitesi veya görev bütçesi.

Abonelikte marjinal parasal maliyet düşük olabilir, ancak kota tüketimi ücretsiz değildir. Yerel çalıştırmanın da gecikme ve kaynak maliyeti vardır.

### Gerçek LLM değerlendirmesi eksik

Kullanıcının “yeni mantıkla toplu atama yapıyor olsa” beklentisi bakımından cevap net: **Henüz bunu görmediniz. Bir referans algoritmasının ne yapacağını gördünüz.**

Minimum değerlendirme önerim:

- Sekiz ayırt edici senaryo: iki abonelik, abonelik/API, yerel/API, üç sağlayıcı, tek sağlayıcı, düşük kota, görsel yetenek eksikliği ve tamamen kullanılamayan kadro.
- Ürünün mevcut varsayılan danışmanını, gerçek production prompt ve çıktı sözleşmesiyle çalıştırın.
- Senaryo başına üç tekrar: toplam 24 çağrı. Önceki sürümle karşılaştırılacaksa 48 çağrı.
- Başlangıç için örneğin 10 USD toplam harcama tavanı koyun; tahmin tavanı aşıyorsa kapsamı açıkça küçültün.
- Ham cevap, doğrulama sonucu, otomatik düzeltmeler, nihai seçim ve maliyeti saklayın.

Kabul ölçütü: nihai çıktılarda sıfır sert kural ihlali, önceden tanımlanmış kritik senaryo beklentilerinin tamamının karşılanması ve kör değerlendirmede önceki sürüme göre kalite gerilemesi görülmemesi. Ham cevapların hata oranını ayrıca raporlayın.

Bu küçük deney istatistiksel kesinlik sağlamaz; ancak mevcut referans koşumundan çok daha güçlü ürün kanıtı üretir.

## 2. Çalışan lider fallback'i

### Doğru kararlar

Şu tercihleri özellikle korurdum:

- Yalnızca kayıtlı fallback hedefinin kullanılması.
- Görev başına tek devir.
- Görünür çıktı başladıktan sonra otomatik tekrar yapılmaması.
- Agent geçmişi, izinler, araçlar ve checkpoint'lerin korunması.
- Otomatik devrin kalıcı kullanıcı tercihini değiştirmemesi.
- Devir ve reddetme olaylarının yayınlanması.

Bunlar iyi bir başlangıç. Özellikle kontrolsüz fallback zincirlerinden kaçınmanız doğru.

### P0: Kayıtlı fallback, sınırsız harcama izni değildir

Bir API sağlayıcısını yedek olarak seçmek, kullanıcının mevcut görevin bütün geçmişini o sağlayıcıya göndererek herhangi bir tutarda harcama yapılmasını kabul ettiği anlamına gelmez.

Otomatik devir için açık politika gerekir:

- Hangi sağlayıcılara geçilebilir?
- Metered harcamaya izin var mı?
- Görev ve oturum başına ek maliyet sınırı nedir?
- Fiyat bilinmiyorsa ne olacak?
- Kullanıcı etkileşimi mümkün değilse geçiş reddedilecek mi?

Önceden açıkça verilmiş, kapsamı ve bütçesi belli izin yeterlidir. Her devirde yeniden soru sormak zorunda değilsiniz. Ancak mevcut açıklamadaki kayıtlı hedef kontrolü bunun yerine geçmiyor.

### P0: Asıl gözden kaçan risk veri aktarımı

Lider değiştiğinde yalnızca model değişmiyor. **Kaynak kodu, konuşma geçmişi, araç sonuçları ve potansiyel olarak hassas proje bilgileri başka bir veri işleyicisine aktarılıyor.**

Özellikle yerelden buluta geçişte bu kritik.

Dosya okuma izninin korunması, okunan dosyanın başka sağlayıcıya gönderilmesine izin verildiği anlamına gelmez. Workspace düzeyinde sağlayıcı izinleri ve veri aktarım politikası uygulanmalı. Uygun izin yoksa otomatik geçiş engellenmeli.

### P0: Context ve tekrar güvenliği

Context penceresinin bilinmemesini uygunluk olarak kabul etmeyin.

Hedef modelin doğrulanmış kapasitesi; sistem mesajları, araç şemaları, geçmiş, sağlayıcıya özgü serileştirme ve çıktı rezerviyle birlikte değerlendirilmelidir. Bilgi bulunamazsa otomatik devir durmalı.

Ayrıca kullanıcıya görünür metin üretilmemiş olması, işlemin hiçbir yan etki oluşturmadığını kanıtlamaz. Adaptörün kısmi tool-call üretimi, callback'ler, yarım kalan stream ve önceki adımda tamamlanmış araç işlemleri incelenmeli.

**Aynı model çağrısını yeniden denemek, aynı araç işlemini yeniden çalıştırmamalı.** Bunu özellikle dosya değişikliği ve komut çalıştırma içeren çok adımlı testlerle kanıtlayın.

### Kadro bütünlüğü ve alt ajanlar

Devir öncesinde yeni liderle kadroyu yeniden doğrulayın.

- Lider yeterlilik tabanını karşılamıyorsa otomatik geçişi reddedin veya açıkça sınırlı çalışma moduna geçin.
- Yeni lider mevcut denetçiyse bağımsızlık kaybını görünür kılın.
- Yeni alt ajan başlatmadan önce bütçe ve rol uygunluğunu yeniden hesaplayın.
- Çalışan alt ajanları sırf lider değişti diye başka sağlayıcıya taşımayın.

Alt ajanların mevcut işlemlerini tamamlaması tutarsızlık değildir. Onların çalışma ortası fallback'i ayrı bir yaşam döngüsü ve hata yönetimi problemidir.

Model seviyesinde effort doğrulaması ise lab ve runtime arasında ortak bir yetenek çözümleyicisine taşınmalı. Aynı uygunluk sorusuna iki katmanın farklı cevap vermesi kabul edilemez.

# Gizli varsayımlar ve yanıltıcı noktalar

- **“Held başlangıcı, çalışan lider fallback'ini temsil ediyor.”** Hayır. Başlangıçta kullanılamayan lideri elemek ile görev ortasında geçmişi koruyarak lider değiştirmek farklı davranışlardır.
- **“3113 test geçti, risk düşük.”** Regresyon açısından olumlu; yeni durum makinesinin gerçek adaptör davranışıyla uyumunu kanıtlamaz.
- **“Üç reviewer turu bağımsız doğrulama sağladı.”** Reviewer aynı gereksinimleri ve varsayımları kabul ettiyse uygulama hatalarını yakalayabilir, yanlış ürün hedefini değil.
- **“Subscription türü ve allowance yokluğu eski özel durumla eşdeğer.”** Bu semantik eşitlik kanıtlanmalı. Bilinmeyen allowance, sınırsız kullanım veya farklı bir ölçüm mekanizması anlamına gelebilir.
- **“Finally ile geri yüklemek izolasyon sağlar.”** Süreç genelindeki mutable tablolar eşzamanlı çağrılarda hâlâ risklidir. CLI için kabul edilebilir olsa da paralel test veya servis kullanımı için süreç izolasyonu ya da açık bağımlılık enjeksiyonu tercih edilmeli.
- **“16 senaryo plan çeşitliliğini temsil ediyor.”** Yedi profil ve çoğunlukla tek plan, planlar arası davranışı yeterince sınamıyor. Sağlayıcı sayısı ile karar alanı kapsamını karıştırıyorsunuz.

# P0/P1/P2 düzeltmeler

## P0 — Merge öncesi

1. Metered geçiş için açık harcama politikası ve uygulanabilir bütçe sınırı ekleyin.
2. Sağlayıcılar arası veri aktarım iznini doğrulayın.
3. Bilinmeyen context kapasitesinde otomatik devri engelleyin; model seviyesinde effort doğrulayın.
4. Çok adımlı, araç kullanan görevlerde tekrar ve yan etki güvenliğini kanıtlayın.
5. Raporu düzeltin: referans seçimi, gerçek danışman çıktısı, başlangıç fallback'i ve çalışma ortası devir ayrı sonuçlar olsun.
6. Bu güvenceler hazır değilse otomatik fallback'i varsayılan kapalı bir özellik olarak tutun.

## P1 — Sonraki ürün iterasyonu

**Önce ortak gerçek plan ve yetenek altyapısını kurun; laboratuvarı bunun tüketicisi yapın.**

Her ticari paket için ayrı davranış kodlamak yerine şu arketipleri tanımlayın:

- Kullanımı okunabilen abonelik.
- Kullanımı okunamayan abonelik.
- Çok pencereli veya havuz bütçeli abonelik.
- Ölçümlü API.
- Yerel kaynak.

Planlar bu arketiplerin deklaratif override'ları olsun. Ticari isim, fiyat, entitlement, kullanım penceresi, ölçüm kaynağı ve doğrulama tarihi ayrı alanlarda tutulsun.

Önce mevcut gerçek bağlantılarda plan çeşitlerini genişletin. Ardından kimlik doğrulama, erişim hakkı, fiyatlandırma ve kota davranışı doğrulanmış yeni sağlayıcıları ekleyin. Bir planın ticari olarak mevcut olması, harness tarafından teknik olarak kullanılabileceği anlamına gelmez.

Aynı iterasyonda:

- Gerçek snapshot destekli hybrid lab kurun.
- Pairwise senaryo üretimini ve kritik elle yazılmış vakaları birleştirin.
- Gerçek danışman değerlendirmesini çalıştırın.
- Devir sonrası kadro bütünlüğü kontrolünü ekleyin.
- Gerçek adaptörlerin kota hata sınıflandırmasını kayıtlı hata örnekleri ve kontrollü entegrasyon testleriyle doğrulayın.

## P2 — Kanıt oluştuktan sonra

- Görev karmaşıklığına duyarlı effort optimizasyonu.
- Çalışan alt ajanların bağımsız fallback mekanizması.
- Uzun görevlerde güvenli context küçültme ve devir.
- Sağlayıcı bazlı güvenilirlik ve maliyet telemetrisi.
- Geçici 429 ve 5xx hataları için ayrı retry/devir politikaları.

# Yapılmaması gerekenler

- Her ticari planı ayrı `if provider == ...` dallarıyla kodlamayın.
- Gerçek isimli sentetik modellerle ürün kalitesi sıralaması yayımlamayın.
- Sırf kadro çeşitli görünsün diye yetersiz denetçi atamayın.
- 429, kimlik doğrulama hatası, context overflow ve kota tükenmesini tek fallback tetikleyicisinde birleştirmeyin. İlk sürümün dar `UsageLimitError` kapsamı doğru.
- Gerçek kota tüketerek hata üretmeyi zorunlu test stratejisi yapmayın; adaptör seviyesinde kontrollü hata enjeksiyonu kullanın.
- Mevcut 16 senaryoyu 100'e çıkararak değerlendirme metodolojisindeki eksikliği gizlemeyin.

# Son hüküm

**Ben bu commit'i mevcut haliyle, otomatik lider fallback'i etkin bir ürün özelliği olarak merge etmezdim.** Laboratuvarı deneysel araç olarak, iddiaları düzeltilmiş biçimde ayrı merge edebilirdim. Fallback'i ise P0 güvenceleri tamamlanana kadar kapalı tutardım.

Kullanıcının şüphesi yerinde. Özellikle birbirinin aynısı görünen kadrolar, gerçek plan farklılıklarının sonuçlara yansımaması ve denetçi seçimleri sorgulanmalı. Ancak bunların gerçek danışmanın başarısızlığı olduğunu söylemek de mevcut kanıtların ötesine geçer.

En temel akıl yürütme hatanız şu: **Kendi kurallarınızın kendi ürettiğiniz veriler üzerinde kendi referans algoritmanız tarafından ihlal edilmemesini, kullanıcı açısından doğru karar üretildiğinin kanıtı olarak değerlendirmeye yaklaşıyorsunuz.**

Bir sonraki turun hedefi daha fazla özellik veya daha fazla PASS olmamalı. Gerçekçi girdiler, bağımsız kalite ölçütleri ve güvenli çalışma zamanı davranışıyla mevcut iddiaları yanlışlamaya çalışmak olmalı. O sınamadan sonra ayakta kalan davranışlara güvenebilirsiniz.
