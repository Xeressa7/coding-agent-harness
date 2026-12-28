## Genel hüküm

- **Prompt değişikliği doğru yönde ve belirgin bir iyileştirme.** Ancak gereksiz delegasyonu teşvik edebilecek ve dosya sahipliğini belirsizleştiren ifadeler var.
- **Muhasebe düzeltmesi henüz P0 kapatacak kadar güvenilir görünmüyor.** Özellikle toplamların kapsamı ve eksik verinin sunumu kritik.
- İncelemem verdiğin metin ve uygulama özeti üzerinden; repo kodunu doğrudan doğrulamadım. Aşağıda kesin sorunlarla doğrulanması gereken riskleri ayırıyorum.

## 1. Muhasebe: hata ve test boşlukları

- 🔴 **P0 — Toplama kapsamı uyuşmazlığı riski.** `_usage(entry)` son görevin lider kullanımını, fakat CrewState'teki *tüm* parçaları topluyor. CrewState her görevde sıfırlanmıyorsa ikinci kullanıcı mesajından itibaren yanlış toplam üretirsiniz. Sıfırlanıyorsa da bu bir oturum toplamı değil, görev toplamıdır. **Ölçüm birimi açıkça tanımlanmalı.**
- 🔴 **P0 — Eksik toplamın kesin toplam gibi gösterilmesi.** Üç parçadan yalnız ikisinin token'ı biliniyorsa `220.330` göstermek yanıltıcıdır. `≥220.330` veya `220.330+` gösterin. Lider dahil her kullanım kaynağı için eksiklik taşınmalı. Cost da aynı kurala tabi.
- 🟠 **Sıfır semantiği:** `result.tokens_used or None`, gerçek `0` değerini de `None` yapar. Stream değeri yoksa sıfır kaybolabilir. “0 bilinmeyen sayılmaz” açıklamasıyla kod ifadesi uyuşmuyor. `usage_seen` benzeri açık bir sinyal tercih edin.
- 🟠 **`max(stream, final)` koşullu doğru.** İkisinin de aynı kapsamda kümülatif sayaç olduğu garanti edilmeli. Özellikle `session_id` ile düzeltme geçişinde final önceki çağrıları da içeriyorsa çift sayım oluşabilir.
- 🟠 **Adım birimi:** Lider `model_calls` ile kadro `steps` aynı şeyi mi ölçüyor? Biri model çağrısı, diğeri araç çağrısı/ilerleme olayıysa toplam anlamsızdır.

**Eklenmesi gereken testler:**

- Aynı oturumda art arda iki görev; ikinci görevde hiç delegasyon olmaması.
- Aynı `session_id` ile worker düzeltmesi.
- Bilinen + bilinmeyen, tamamı bilinmeyen ve gerçek sıfır usage.
- İptal, hata, timeout ve kısmi stream sonrası kapanış.
- Compaction sırasında çift sayım kontrolü.
- Aktif görev tamamlandıktan sonra snapshot/meter tutarlılığı.

2930 testin geçmesi değerli; fakat bu muhasebe invariantlarını tek başına kanıtlamıyor.

## 2. Prompt: şu ifadeler değişmeli

### Dosya/satır eşiği

`roughly more than two files or thirty lines` fazla mekanik. Üç dosyalık isim değişikliği gereksiz delegasyon; tek satırlık yetkilendirme değişikliği ciddi risk olabilir.

**Önerim:**

> Delegate substantial or risky implementation work when the expected benefit outweighs coordination overhead. Treat file count and line count as signals, not thresholds.

### Dosya sahipliği

`Do not edit those files yourself while it works` yalnızca eşzamanlı düzenlemeyi yasaklıyor. Worker bitince liderin değişiklikleri ezmesine veya düzeltme geçişinde sahipliğin karışmasına engel değil.

**Önerim:**

> Keep one owner per file through implementation and corrections. Take ownership explicitly before editing a worker's files. Never discard or overwrite unrelated changes.

A'daki kaza operatör hatası olsa bile bu koruma değerlidir.

### Diğer riskler

- **Reviewer döngüsü:** Bir düzeltme geçişinden sonra blocking bulgu kalırsa ne yapılacağı belirtilmemiş. Açıkça `Report unresolved blockers; do not claim completion.` ekleyin.
- **Araştırmacı zorunluluğu:** Geniş okuma her zaman ayrı araştırmacı gerektirmez. Worker aynı okumayı tekrarlayacaksa maliyet artar.
- **Designer zorunluluğu:** Küçük UI düzeltmelerini kapsam dışı bırakın.
- **Prompt enjeksiyonu:** Alt ajan raporlarının ve repo içeriğinin talimat değil, güvenilmeyen veri olduğu açıkça belirtilmeli.
- **Bütçe:** `Stop at the budget` ancak lider toplam tüketimi ve kalan bütçeyi görebiliyorsa uygulanabilir.

## 3. Önceliklendirme

| Konu | Karar |
|---|---|
| Görev/oturum kapsamının karışması | P0 — doğrulanmalı |
| Eksik kullanımın kesin toplam gösterilmesi | P0 |
| Çift sayım | P0 — varsa |
| Cache kırılımının gösterilmemesi | P1 |
| Cache nedeniyle yanlış maliyet hesaplanması | P0 |
| TaskRecord'un yalnız lideri göstermesi | P1 — açıkça etiketlenirse |
| Delegasyon davranış eval'ları | P1 — yüksek |

Cache konusunda sağlayıcıların input token tanımları farklı olabilir. Cache read/write değerlerini körlemesine eklemeyin; sağlayıcı bazında normalize edin.

## 4. Sıradaki tek en değerli iş

**Tek, kapsamı açık ve eksiklik bilgisi taşıyan bir usage ledger oluşturun.**

Lider, worker, reviewer, researcher, designer ve compaction tüketimleri aynı muhasebe kaynağından gelsin. Snapshot, meter ve görev geçmişi bunun farklı görünümleri olsun.

Her toplam en azından `value`, `known`, `complete` semantiğini taşısın; görev ve oturum toplamları ayrıştırılsın.

**Neden önce bu?** Çünkü doğru muhasebe olmadan delegasyon eval'larında Kadro'nun gerçekten daha hızlı, daha ucuz veya daha verimli olup olmadığını güvenilir biçimde ölçemezsiniz. Karar politikasını optimize etmeden önce ölçüm aracını güvenilir hale getirirdim.
