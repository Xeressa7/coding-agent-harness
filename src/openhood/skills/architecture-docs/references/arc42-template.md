# Mimari doküman

<!-- gen:header -->
<!-- /gen:header -->

Bu doküman [arc42](https://arc42.org) şablonunu izler; diyagramlar UML 2.5 (paket, sınıf,
sıralama, etkinlik) ve [C4](https://c4model.com) (Seviye 1 bağlam, Seviye 2 konteyner)
notasyonunu kullanır. Koddan türetilmiş bir mimari özet ve yeni gelen rehberidir; resmî bir
yazılım mimari tanımı (SAD) değildir. Her bilginin kaynağı yazılıdır; ayrıntı aşağıda.

## Bu doküman hakkında

<!-- kaynak: çıkarım + kullanıcı. Okuyucuya dokümanın ne olduğunu, kimin için yazıldığını ve
diyagramların nasıl okunacağını söyler. `(doldur)` yazan yerleri doldur; paydaş tablosuna
projeye özgü satırları ekle. Sürüm ve commit yukarıdaki üretim satırındadır. -->

### Amaç ve kapsam

**Amaç:** (doldur) — bu dokümanın kime ne için yazıldığı, 1-2 cümle.

**Kapsam:** (doldur) — hangi kod/sistem bu dokümanın içinde, hangisi dışında.

**Sürüm:** koddan üretildi satırındaki commit ve tarih (kod).

### Paydaşlar, kaygılar ve görünümler

Her paydaşın kaygısı hangi bölümde, hangi gösterimle karşılanır (ISO/IEC/IEEE 42010 biçimi):

| Paydaş | Kaygı | Bölüm | Gösterim |
|---|---|---|---|
| Yeni geliştirici | Projeyi hızla anlamak, nereden başlayacağını bilmek | 0, 5, 12 | Okuma sırası, ana akış sıralama diyagramı, paket ve sınıf diyagramları, sözlük |
| Danışman | Amaç, kapsam, kararların gerekçesi, kalite hedefleri | 1, 3, 9, 10 | Bağlam diyagramı, karar tablosu, kalite senaryoları |
| Bakımcı | Neyi değiştirince ne etkilenir; borç ve risk | 5, 6, 8, 11 | Bağımlılık grafikleri, sınıf diyagramı, akış diyagramları, borç listesi |

### Gösterim açıklaması

| Diyagram | Kutu | Ok |
|---|---|---|
| Paket bağımlılık grafiği (5.1) | Paket (içindeki modül sayısıyla); iç içe kutu = alt paket | Kesikli ok «import» N: kaynak paketin hedef pakete N import ifadesi; kırmızı kutu: import döngüsündeki paket |
| Modül bağımlılıkları (5.2) | Bileşen (modül ve satır sayısıyla) | Düz ok N: kaynak bileşenin N modülü hedef bileşeni import ediyor |
| Sınıf diyagramı (5.3) | Sınıf; `+` public, `-` private alan ve metot; `<<interface>>` Protocol, `<<abstract>>` ABC, `<<enumeration>>` Enum | `<\|--` kalıtım, `*--` bileşim (sezgisel), oklu çizgi ilişki; `"*"` çok, `"0..1"` isteğe bağlı; bileşim sezgiseldir |
| Sıralama diyagramı (0.2, 6.1) | Katılımcı = koddaki sınıf ya da modül; `actor` = dış kullanıcı | Düz ok çağrı, kesikli ok dönüş; `loop`/`alt` blokları gerçek döngü ve dallanma |
| Etkinlik diyagramı (6.2) | Yuvarlak = başlangıç/bitiş, dikdörtgen = adım, eşkenar dörtgen = karar | Adımlar arası akış |
| Bağlam ve konteyner (3, 5.4) | Sistem, konteyner (süreç, veri deposu) ya da dış sistem | Ok kullanım ya da veri yönü |

Her cümle ve tablo satırı kaynağını taşır: **(kod)** koddan çıkarıldı ve doğrulandı,
**(çıkarım)** kod okunarak yazıldı ama doğrulanmadı, **(kullanıcı, tarih)** ekipten öğrenildi,
**(belge: yol)** projedeki bir notta yazıyor. Bilinmeyen şey uydurulmaz, açık soru olarak işaretlenir.
Görünümler arası tutarlılığı `archdoc.py check` denetler: diyagramdaki her ok (import, metot,
sınıf) kodda gerçekten var olmalıdır; olmayan ok dokümanı geçirmez.

## 0. Yeni gelen için tur

<!-- kaynak: kod + çıkarım. Projeye yeni gelen buradan başlar; 10 dakikada "ne yapar, nereden
okunur, ana akış nedir, nasıl çalıştırılır, ilk değişiklik nerede" cevaplanmalı. -->

### 0.1 Okuma sırası

<!-- gen:tour -->
<!-- /gen:tour -->

### 0.2 Ana akış tek resimde

<!-- kaynak: çıkarım. Birincil kullanım senaryosu için TEK `sequenceDiagram`: kullanıcı
(`actor`) → giriş noktası → çekirdek döngü. Katılımcılar koddaki gerçek sınıf/modül adları,
her ok gerçek bir çağrı; `ad()` biçimli etiketlerin metodu o sınıfta bulunmalı. Altına 3-5
cümleyle akışı anlat. -->

### 0.3 Terimler (adaylar)

<!-- gen:glossary -->
<!-- /gen:glossary -->

### 0.4 Çalıştır ve test et

<!-- gen:run -->
<!-- /gen:run -->

### 0.5 İlk değişiklik nerede

<!-- kaynak: çıkarım. Yeni gelenin küçük bir değişikliği nereden yapacağı: 2-4 madde, her biri
somut dosya yolu ve ilgili testin yolu (ör. "yeni komut eklemek: `…/commands.py`, testi
`tests/test_commands.py`"). Okuma sırası ve bağlantı merkezleri tablosundan başla. -->

## 1. Giriş ve hedefler

<!-- kaynak: kullanıcı. Sistem ne işe yarar (2-3 cümle), en önemli 3 gereksinim, en önemli 3
kalite hedefi (ör. güvenilirlik, anlaşılırlık, hız) ve paydaşlar. Paydaşlar için tablo
iskeleti (bilinmeyen hücreye `Açık soru:`): | Rol | Beklenti | İletişim | -->

## 2. Kısıtlar

<!-- kaynak: kod + kullanıcı. Teknik kısıtlar koddan (dil sürümü, bağımlılıklar); organizasyon
kısıtları (süre, ekip, lisans, zorunlu platform) kullanıcıdan. -->

<!-- gen:constraints -->
<!-- /gen:constraints -->

## 3. Bağlam ve kapsam

<!-- kaynak: çıkarım + kullanıcı. C4 Seviye 1 (sistem bağlamı): sistem tek kutu; kullanıcılar ve
dış sistemler (API'ler, veritabanları, dosya sistemi) etrafında. Dış paketler aşağıda: bunlar dış
sistem adayıdır. Diyagram `flowchart` ile; sistemin kendi kutusunun adı kök paket olsun.
Diyagramın altına dış arayüz tablosu (bilinmeyen hücreye `Açık soru:`):
| Arayüz | Karşı taraf | Protokol/biçim | Yön | -->

<!-- gen:external-packages -->
<!-- /gen:external-packages -->

## 4. Çözüm stratejisi

<!-- kaynak: çıkarım. Temel teknoloji seçimleri ve ana yapı kararı (katmanlı, olay güdümlü…) 3-6
madde; her maddenin nedeni bilinmiyorsa `Açık soru:`. -->

## 5. Yapı taşları

<!-- kaynak: kod. Paket ve modül bağımlılık grafikleri ile sınıf diyagramları koddan üretilir;
konteyner görünümünü (5.4) sen çizersin. Altına her bileşen için tek cümle sorumluluk yaz
(çıkarım). -->

### 5.1 Paket bağımlılık grafiği

<!-- gen:packages -->
<!-- /gen:packages -->

### 5.2 Modül bağımlılıkları (arc42 yapı taşı seviye 1)

<!-- gen:components -->
<!-- /gen:components -->

### 5.3 Sınıflar (UML)

<!-- Önce genel bakış (en çok başvurulan sınıflar), sonra bileşen başına en fazla 5 sınıf; veri
sınıfları alan sayısıyla listelenir. Kalıtım `<|--`, bileşim `*--` (kurucuda yaratılan), ilişki oklu çizgi (tip ek açıklaması). -->

<!-- gen:classes -->
<!-- /gen:classes -->

### 5.4 Konteynerler (C4 Seviye 2)

<!-- Çıkarım. Çalışan süreçler ve veri depoları (CLI süreci, sunucu, veritabanı, kuyruk) ve
aralarındaki iletişim için `flowchart`; kutu başına teknoloji yaz. Tek süreçli kütüphanede
tek konteyner yeterlidir ya da bu alt bölümü `Açık soru:` ile bırak. -->

## 6. Çalışma zamanı

### 6.1 Akışlar (sıralama diyagramı)

<!-- kaynak: çıkarım. En önemli 1-3 akış için UML sıralama diyagramı (`sequenceDiagram`).
Katılımcı adları koddaki modül ya da sınıf adı olsun; kullanıcı gibi dış aktörler `actor` ile.
Kodda gerçekten varsa `loop` ve `alt`/`opt` blokları ve önemli çağrıların dönüş mesajları
(kesikli ok). Doğrulayıcı: arayan modül çağırılanı import etmeli, `ad()` etiketindeki metot çağırılan
sınıfta bulunmalı. -->

### 6.2 Ana döngü (etkinlik diyagramı)

<!-- kaynak: çıkarım. Ana döngü için `flowchart TD`; ilk satırı `%% activity`. Karar düğümleri
`{...}`. Koddaki işlev/metot adlarını `ad()` ya da `Sinif.metot()` biçiminde yaz; doğrulayıcı
bunların kodda olmasını ister. Kodda gerçek bir giriş ve çıkış varsa `([Başlangıç])` ve
`([Bitiş])` düğümleri koy. -->

## 7. Dağıtım

<!-- kaynak: kod + çıkarım. Giriş noktaları ve dağıtım dosyaları koddan. Dağıtım ve altyapı
görünümü: düğümler (makine, kapsayıcı, bulut servisi), her yapı taşının hangi düğümde
çalıştığı ve nasıl kurulup çalıştırıldığı çıkarım; tablo: | Yapı taşı | Düğüm | Not |. -->

<!-- gen:deployment -->
<!-- /gen:deployment -->

## 8. Kesişen kavramlar

<!-- kaynak: çıkarım. Hata yönetimi, kayıt (log), yapılandırma, güvenlik/izin, test yaklaşımı:
her biri 1-3 cümle ve örnek dosya yolu. -->

## 9. Mimari kararlar

<!-- kaynak: git + kullanıcı. Önemli kararlar Nygard ADR biçiminde tabloya yazılır; "neden"
koddan çıkmaz, bilinmiyorsa kullanıcıya sor, hücreye `Açık soru:` yaz. Tablo iskeleti:
| Bağlam | Karar | Durum | Sonuçlar | Elenen alternatifler |
Durum: önerildi, kabul, değiştirildi ya da geçersiz. En az bir satır gerekir. -->

<!-- gen:git-decisions -->
<!-- /gen:git-decisions -->

## 10. Kalite gereksinimleri

<!-- kaynak: kullanıcı. Önce küçük bir kalite ağacı (madde işaretli liste: kalite → alt nitelik),
sonra 1. bölümdeki hedefler için 2-4 ölçülebilir senaryo. Tablo iskeleti:
| Kalite | Kaynak/Uyaran | Ortam | Yanıt | Ölçü |
Ölçü bilinmiyorsa hücreye `Açık soru:` yaz. -->

## 11. Riskler ve teknik borç

<!-- kaynak: çıkarım + kullanıcı. Koddan görülen riskler (testsiz bileşen, büyük modül, TODO
yoğunluğu) ve ekibin bildiği borçlar. -->

<!-- gen:debt -->
<!-- /gen:debt -->

## 12. Sözlük

<!-- kaynak: kod + kullanıcı. Projede özel anlamı olan terimler (sınıf ve kavram adları); 0.3'teki
adaylardan rafine et. Anlamı koddan açık değilse `Açık soru:`. -->
