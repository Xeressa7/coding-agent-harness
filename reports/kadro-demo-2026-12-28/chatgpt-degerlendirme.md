## 1. Tabloyu nasıl okumalı?

- **Temiz koşu kaynak kullanımı açısından daha iyi görünüyor:** 6:44’e karşı 14:48; 2,68M’ye karşı 6,07M token. Maliyet farkı ise küçük: **$1,14’e karşı $1,23**, yaklaşık %7 daha düşük.
- **Bu, B’nin daha kaliteli olduğunu kanıtlamaz.** İki koşuda da testler geçmiş, fakat çıktılar ve değişiklik kapsamları farklı. Kodları, testlerin kapsadığı eşzamanlı kapanış senaryolarını ve yarım dosyaya karşı korumayı bağımsız incelemeden doğruluk veya bakım kalitesi karşılaştırılamaz.
- **B’de araştırmacı ve işçi çağrılmaması tek başına hata değil.** Talimat, bağımlı adımlarda veya küçük/tek dosyalık işlerde liderin tek başına çalışmasına izin veriyor. Dosya sayısı da tek başına işlerin bağımsız olduğunu göstermez. Araştırmanın genişliği ve değişikliklerin gerçekten bağımsız olup olmadığı bilinmeden kararın doğru olduğunu da söyleyemeyiz.
- **Denetçi çağrılması olumlu ve talimatla uyumlu.** Windows bulguları denetimin somut değer ürettiğini gösteriyor. Ancak düzeltmelerin ardından tekrar bağımsız denetim yapıldığı belirtilmemiş; bunu doğrulamak gerekir.
- **A’daki dağıtımı kendiliğinden davranış kanıtı saymamak gerekir:** Operatör açıkça rol sırasını dayatmış. Üstelik kaza sonrası dört dosyanın geri konması ek maliyet ve risk yaratmış; bunun kadroya özgü olup olmadığı bilinmiyor.

## 2. Kadro vaadi çalışıyor mu; ne değişmeli?

**Kısmen çalışıyor, ama vaadin tamamı gösterilmiş değil.** Her iki koşuda da farklı bir model denetçi olarak kullanılmış; A’da araştırmacı ve işçiler de kullanılmış. B ise rol atamanın, liderin işleri kendiliğinden o rollere dağıtacağını garanti etmediğini gösteriyor. Bu, ürün vaadi “gerektiğinde kullanabilir” ise farklı, “çok modelli kadroyu etkin kullanır” ise daha ciddi bir beklenti açığıdır.

- **Ürün talimatı:** Liderin takdir yetkisini koruyun; ama “geniş arama” ve “bağımsız değişiklik” ölçütlerini örneklerle netleştirin. Önemsiz olmayan düzeltmelerde bağımsız denetimi açıkça koruyun; denetim sonrası anlamlı düzeltmelerde yeniden denetim koşulunu tanımlayın.
- **Maliyet ve denetim:** Çağrı sayısını başarı metriği yapmayın. B’de lider, A’daki liderden daha pahalıya mal olmuş; toplam maliyetler ise birbirine yakın. Model seçimini yalnız token sayısına göre değil, toplam maliyet, süre, kalite ve koordinasyon riskine göre değerlendirin.
- **Arayüz:** Başlıkta **kadro dahil toplam maliyeti** gösterin; lider ve alt ajan dökümünü ayrıca açın. Token ve adımlarda da aynı kapsamı kullanın. “İş 1 parçada bitti” ifadesi, liderin yaptığı işi dışlıyorsa bunu açıkça belirtin. Alt ajanların sayılmadığı $0,59’u oturumun toplamı gibi sunmak yanıltıcıdır.

## 3. Gerçekten çok parçalı işlerde kendiliğinden dağıtım

- Liderden işe başlamadan kısa bir **ayrıştırma kararı** isteyin: bağımlılıklar, paralelleşebilir işler ve her biri için rol.
- **Bağımsız ve çakışmayan** düzenlemeleri işçilere verin; kapsam ve dosya sahipliğini çağrıda belirtin. Bağımlı işleri sırayla yürütün.
- Geniş keşif gerektiğinde araştırmacıyı düzeltmeden önce çağırın; keşif dar ise liderin doğrudan ilerlemesine izin verin.
- Lider tek başına ilerliyorsa **kısa gerekçesini kaydedin**; kullanıcıya onay sorarak akışı gereksiz yere bölmeyin.
- Denetçiye kabul ölçütlerini verin: eşzamanlı kapanış, oturum izolasyonu, atomik yazım ve Windows dahil platform davranışı.
- Aynı görevleri birden fazla tekrarla ve farklı görev tiplerinde ölçün: **toplam maliyet/süre, doğruluk, regresyon, yeniden iş ve ajan başına katkı**. Zorunlu dağıtım ile lider takdirini karşılaştırın; tek koşuya bakarak varsayılanı değiştirmeyin.
