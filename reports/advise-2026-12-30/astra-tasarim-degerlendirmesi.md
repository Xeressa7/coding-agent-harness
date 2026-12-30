# Astra — Production Advise tasarım kapısı

**Hüküm: Production Advise PR'ına GO. Yeni seçim politikasına NO-GO.**

PR-4'ü öne almıyorum. Kullanıcının istediği şey optimizer araştırmasının devamı değil, çalışan ürünün güvenilir hale gelmesi.

Ama sana bir noktada karşı çıkıyorum: **Deterministik bir motorun olması, deterministik olarak tek bir kadro seçmemiz gerektiği anlamına gelmiyor.** A seçeneğini tarif ettiğin haliyle uygularsan, henüz kanıtlamadığımız optimizer objective'ini başka bir isimle production'a sokarsın.

## 1. Mimari kararı: E — Deterministik kanıt motoru, seçilebilir kadro

A'nın mimarisini alıyorum, otomatik kazanan belirleme kısmını çıkartıyorum.

| Seçenek | Karar | Gerekçe |
|---|---|---|
| A | Revize ederek kabul | Tek motor doğru; tek kazanan için henüz yeterli temel yok. |
| B | Ret | İki ayrı otorite yaratıyor. LLM ile referans çeliştiğinde kullanıcı yeniden hakem oluyor. |
| C | Ret | Geçiş adımı olabilir ama asıl ürün problemini çözmüyor. |
| D | Ret | Araştırma belirsizliği, mevcut kanıtı kullanıcıya göstermemizi engellemiyor. |
| **E** | **GO** | Tek kanıt motoru, açık alternatifler, ortak doğrulama, kullanıcı kontrollü seçim. |

Ürün sözleşmesi:

> Harness neyin uygun olduğunu, hangi kanıta dayandığını ve alternatiflerin neyi değiştirdiğini gösterir. Kullanıcı hangi ödünleşimi kabul edeceğini seçer.

## 2. Production UX sözleşmesi

### `/model advise`

Default tamamen deterministik, offline çalışabilen, LLM gerektirmeyen bir panel olmalı.

Dört bölüm:

1. **Mevcut kadro:** Atanmış roller, effort, fallback, aktif katmanlar ve mevcut kadronun check sonucu.
2. **Rol bazlı alternatifler:** Bağlı modellerin capability, benchmark role-fit, fiyat ve kota bilgileri.
3. **Kadro değerlendirmesi:** Kullanıcının oluşturduğu taslağın mevcut kadrodan farkı, check sonucu ve somut trade-off'lar.
4. **Uygulama önizlemesi:** Yazılacak roller, değişecek fallback'ler ve açılacak katmanlar.

Örnek görünüm — değerler temsili:

```text
WORKER
                         Fit    Cost     Quota     Evidence
  Model A / high          87    yüksek    42%       measured
  Model B / medium        83    düşük     76%       measured
  Model C / high           —    unknown     —       missing

Current: Model B / medium

A → B: 4 puan daha düşük ölçülmüş role-fit, daha düşük maliyet.
C: Karşılaştırılabilir benchmark kanıtı yok.
```

Burada **A daha iyi modeldir** demiyoruz. Ölçülen farkı gösteriyoruz.

- Effort, modelden bağımsız kaybolmamalı; kanıt hangi effort'a aitse o gösterilmeli.
- Fallback ayrı ve görünür olmalı. Otomatik türetiliyorsa kaynağı belirtilmeli.
- Reviewer family gibi kadrolar arası bağımlılıklar tekil aday uygunluğuyla karıştırılmamalı.
- Mevcut kadro yoksa boş taslakla başlanmalı; kanıtsız bir kadro sessizce doldurulmamalı.

### LLM'in rolü

**Default yoldan çıkar. İlk PR'da anlatıcı olarak da kullanmam.**

Deterministik veriyi anlatmak için ikinci bir hata, maliyet ve gecikme kaynağına ihtiyacımız yok. Gerekçeler yapılandırılmış veriden şablonla üretilsin.

Mevcut LLM proposal özelliğini kaybetmemek için açık opt-in olarak koruyabilirsin:

`/model advise --propose`

- Kullanıcı açıkça LLM çağrısı ister.
- Üretilen kadro yalnızca bir taslaktır.
- Aynı evidence motorundan ve aynı `crew_proposal.check()` doğrulamasından geçer.
- LLM gerekçesi, ölçülmüş kanıt gibi sunulmaz.
- Hata veya iptal durumunda deterministik panel kullanılabilir kalır.

Bu B değil: ikinci bir danışman otoritesi yok; LLM yalnızca ortak değerlendirme yüzeyine taslak getiriyor.

### `--rules`

**Alias yap.** İlk PR'da kaldırma.

`/model advise` ve `/model advise --rules` aynı deterministik sonuçları üretmeli. Eski fiyat/leader-order danışmanı artık bu komutun arkasında çalışmamalı.

### `apply`

- Yalnızca kullanıcının gördüğü ve açıkça seçtiği **tam kadro taslağını** yazar.
- Taslak seçilmemişse yazmaz.
- Apply sırasında yeniden doğrular; girdiler veya sonuç değiştiyse yeni önizleme ve onay ister.
- Mevcut check'in engelleyici kurallarını aşmaz.
- Katmanların mevcut apply davranışı korunabilir; ancak açılacak katmanlar onaydan **önce** gösterilir.
- İptal, hata veya eksik doğrulama durumunda kısmi yazım olmaz.

`--rules apply` sözdizimi korunabilir; eski motorun seçimini sessizce uygulama davranışı korunmamalı. Bu bilinçli bir davranış değişikliği.

## 3. Production kanıt sınırı

| Veri / kural | Production kararı |
|---|---|
| CAPABILITY snapshot | Kullan |
| Ölçülmüş benchmark role-fit | Kullan; task-success garantisi olarak sunma |
| Mevcut `crew_proposal.check()` | Aynen kullan |
| Fiyat, plan, kota, availability | Kaynağı ve bilinirlik durumuyla göster |
| Karşılaştırılabilir ham skor farkları | Göster |
| Worker-fit floor / tolerance | **Girmez** |
| Gap severity ve ücretlendirmesi | **Girmez** |
| FEASIBLE-first objective | **Girmez** |
| A(4000), A(6000) veya türevi eşikler | **Girmez** |
| Exact/non-exact opportunity cost | **Girmez** |
| L/K/W arasından production default seçimi | **Girmez** |

PR-3'teki 20F/12D ile 12F/20D dağılımı profil üstünlüğünün kanıtı değil. A(6000+)'ın bloklanması da A(4000)'in doğru ürün kararı olduğunu göstermiyor.

**Bunu niyetle değil, mimariyle garanti et:** Production advise modülü lab optimizer, deney profilleri, objective veya opportunity-cost kodunu import etmemeli. Bağımlılık sınırını testle kilitle.

## 4. Deterministik seçim meselesi

Burada kritik ayrım:

**`check()` bir doğrulayıcıdır; bir sıralama fonksiyonu değildir.**

İki kadro da check'ten geçiyorsa ve biri daha yüksek worker-fit, diğeri daha düşük maliyet sunuyorsa, hangisinin kazanacağı mevcut check'ten çıkarılamaz.

Dolayısıyla:

- `advisor.leader_order` kullanma.
- Legacy optimizer'ı default yapma.
- Toplam role-fit maksimize etme.
- En ucuz geçen modeli otomatik seçme.
- Yeni ağırlıklı skor icat etme.

Bunun yerine:

- Rol bazında karşılaştırılabilir ölçümleri açıkça sırala veya filtrelenebilir sun.
- Fiyat, kota ve role-fit görünümünü ayrı tut.
- Eşitliklerde yalnızca kararlı gösterim sırası kullan; provider/model adı bir tercih sinyali olmasın.
- Kullanıcı bir rolü değiştirdiğinde bütün taslağı yeniden değerlendir.
- Kullanıcının seçmediği diğer rolleri sessizce değiştirme.

**İlk PR'da bütün kadro kombinasyonlarını enumerate etmek de gerekmiyor.** Rol alternatifleri ve seçilen tam kadronun doğrulanması yeterli.

Bu nedenle panel “geçerli kadro bulunamadı” iddiasında bulunmamalı; kapsamlı arama yapılmadıysa yalnızca “bu taslak doğrulanamadı” demeli.

## 5. Implementation kapsamı

Dosya isimleri öneridir; mevcut ağaçta karşılıkları kullanılmalı.

| Alan | Değişiklik |
|---|---|
| `core/advise_evidence.py` | Yeni saf değerlendirme motoru; snapshot → rol kanıtları ve alternatifler |
| `core/advise_draft.py` | Taslak, karşılaştırma, check adaptörü, apply önizlemesi |
| `core/advisor.py` | Legacy danışmanı advise komut yolundan çıkar; diğer tüketicileri kırma |
| `crew_proposal` | Mevcut check semantiğini koru; LLM proposal'ı opt-in yola taşı |
| CLI command handler | Default ve `--rules` birleştir; taslak seçimi, compare ve apply akışını bağla |
| Desktop/TUI | Aynı yapılandırılmış raporu render et; ayrı karar mantığı yazma |
| Config/apply | Önizleme, güncellik kontrolü, kullanıcı onayı ve bütünlüklü yazım |

Tek ortak API yeterli:

- `inspect(snapshot, current_crew) → AdviceReport`
- `evaluate(snapshot, draft) → DraftEvaluation`
- `compare(current, draft) → AdviceDiff`
- `preview_apply(evaluation) → ApplyPreview`

Snapshot; capability sürümü, benchmark kaynağı, model/effort bilgisi, kullanılabilirlik, kota ve fiyatın bilinirlik durumunu taşımalı.

Core kendisi ağ çağrısı yapmamalı. Kota yenileme gerekiyorsa ayrı ve açık bir işlem olmalı.

## 6. Acceptance kapısı

Aşağıdakiler geçmeden production advise tamamlandı demem.

### Kanıt ve determinizm

- Aynı snapshot + aynı kadro → aynı yapılandırılmış rapor.
- Provider/model giriş sırası sonucu değiştirmez.
- Tek provider, çok provider, aynı family, farklı family, yerel model ve daha önce tanınmayan provider testleri.
- Model/provider isimleri değiştirilip aynı metadata verildiğinde tercih davranışı değişmez.
- Eksik benchmark **sıfır skor değildir**.
- Unknown cost **ücretsiz değildir**.
- Okunamayan kota **sınırsız veya tükenmiş değildir**.
- Eksik effort ölçümü başka effort'tan sessizce devralınmaz.
- Default ve `--rules` aynı raporu üretir; sıfır LLM çağrısı.

### Doğrulama ve uygulama

- Mevcut `crew_proposal.check()` fixture'larında sonuçlar değişmez.
- Capability, reviewer family ve fallback ihlalleri ortak değerlendirmede görünür.
- Rol değişikliği sonrası kadro bağımlılıkları tekrar kontrol edilir.
- Compare'da görülen kadro ile apply edilen kadro birebir aynıdır.
- Stale snapshot, değişmiş config, iptal, LLM hatası ve yazım hatasında güvenli davranılır.
- Kullanıcı onayı olmadan roller, katmanlar ve config değişmez.

### Regresyon

- `test_plan_capacity`: Kapasite ve plan davranışı korunur.
- `test_crew`: Rol ve katman uygulama davranışı korunur.
- `crew_proposal` testleri: Legacy check/policy semantiği korunur.
- Mevcut advise testleri: Eski motorun kendi kontratıyla yeni CLI kontratı ayrıştırılır.
- CLI/Desktop/TUI golden testleri: Aynı rapor, aynı kanıt ve aynı check sonucu.

**“Kanıt yok” kriteri:** Karşılaştırılabilir ölçüm yoksa üstünlük iddiası yok. Gerekli veri olmadığı için doğrulama tamamlanamıyorsa “doğrulanamadı”. Bunlar mevcut policy'nin açıkça verdiği “uygun değil” sonucundan ayrı tutulmalı.

## 7. PR sırası ve teslimat

### Şimdi — Production Advise PR-1: Unified Evidence & Review

Minimum teslimat:

- [ ] Ortak deterministik evidence motoru
- [ ] Mevcut kadro ve rol bazlı alternatifler
- [ ] Taslak oluşturma/değiştirme ve compare
- [ ] Mevcut check ile ortak doğrulama
- [ ] Görünür fallback, effort, maliyet, kota ve katman etkileri
- [ ] Default / `--rules` birleşmesi
- [ ] LLM proposal'ın açık opt-in olması
- [ ] Güvenli preview → confirm → apply
- [ ] CLI ve mevcut UI yüzeylerinde ortak kontrat
- [ ] Golden, contract ve integration testleri

### Sonra — Research PR-4: Evaluation Discriminability & Boundary Coverage

Bağımsız araştırma hattı olarak devam etsin. Production PR'ının önkoşulu değil.

### Daha sonra — Production Advise PR-2: Recommendation Policy

Ancak değerlendirme kanıtı ve açık ürün kararı oluştuğunda otomatik kadro önerisi, objective, tercih profilleri ve eşikler değerlendirilsin.

---

**Son kararım:** Şimdi production'a gir. Ama optimizer'ı production'a taşıma.

“Advise oturdu” demek, harness'ın her durumda tek bir kazanan ilan etmesi değil; kullanıcının bağlı modelleriyle **neyi neden seçebileceğini, neyi bilmediğimizi ve seçiminin sistemde tam olarak neyi değiştireceğini** görebilmesi demek.

İlk PR'ın başarısını bununla ölçerim.
