# Mimari doküman

<!-- gen:header -->
<!-- /gen:header -->

Bu doküman [arc42](https://arc42.org) şablonunu izler; diyagramlar [C4](https://c4model.com)
seviyelerine göre çizilir. Her bilginin kaynağı yazılıdır: **(kod)** koddan çıkarıldı ve
doğrulandı, **(çıkarım)** kod okunarak yazıldı ama doğrulanmadı, **(kullanıcı, tarih)** ekipten
öğrenildi. Bilinmeyen şey uydurulmaz, `Açık soru:` olarak kalır.

## 0. Yeni gelen için tur

<!-- kaynak: kod + çıkarım. Projeye yeni gelen buradan başlar; 10 dakikada "ne yapar, nereden
okunur, ana akış nedir" cevaplanmalı. -->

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

## 1. Giriş ve hedefler

<!-- kaynak: kullanıcı. Sistem ne işe yarar (2-3 cümle), en önemli 3 gereksinim, en önemli 3
kalite hedefi (ör. güvenilirlik, anlaşılırlık, hız) ve paydaşlar (kim, beklentisi). -->

## 2. Kısıtlar

<!-- kaynak: kod + kullanıcı. Teknik kısıtlar koddan (dil sürümü, bağımlılıklar); organizasyon
kısıtları (süre, ekip, lisans, zorunlu platform) kullanıcıdan. -->

<!-- gen:constraints -->
<!-- /gen:constraints -->

## 3. Bağlam ve kapsam

<!-- kaynak: çıkarım + kullanıcı. C4 Seviye 1 (sistem bağlamı): sistem tek kutu; kullanıcılar ve
dış sistemler (API'ler, veritabanları, dosya sistemi) etrafında. Dış paketler aşağıda: bunlar dış
sistem adayıdır. Diyagram `flowchart` ile; sistemin kendi kutusunun adı kök paket olsun. -->

<!-- gen:external-packages -->
<!-- /gen:external-packages -->

## 4. Çözüm stratejisi

<!-- kaynak: çıkarım. Temel teknoloji seçimleri ve ana yapı kararı (katmanlı, olay güdümlü…) 3-6
madde; her maddenin nedeni bilinmiyorsa `Açık soru:`. -->

## 5. Yapı taşları

<!-- kaynak: kod. C4 Seviye 3 (bileşen) diyagramı ve sınıf diyagramları koddan üretilir. Altına her
bileşen için tek cümle sorumluluk yaz (çıkarım). -->

### 5.1 Paketler (UML paket diyagramı)

<!-- gen:packages -->
<!-- /gen:packages -->

### 5.2 Bileşenler (C4 Seviye 3)

<!-- gen:components -->
<!-- /gen:components -->

### 5.3 Sınıflar (UML)

<!-- Önce genel bakış (en çok başvurulan sınıflar), sonra bileşen başına en fazla 5 sınıf; veri
sınıfları alan sayısıyla listelenir. Kalıtım `<|--`, bileşim `*--` (kurucuda yaratılan), ilişki oklu çizgi (tip ek açıklaması). -->

<!-- gen:classes -->
<!-- /gen:classes -->

## 6. Çalışma zamanı

### 6.1 Akışlar (sıralama diyagramı)

<!-- kaynak: çıkarım. En önemli 1-3 akış için UML sıralama diyagramı (`sequenceDiagram`).
Katılımcı adları koddaki modül ya da sınıf adı olsun; kullanıcı gibi dış aktörler `actor` ile.
Doğrulayıcı: arayan modül çağırılanı import etmeli, `ad()` etiketindeki metot çağırılan
sınıfta bulunmalı. -->

### 6.2 Ana döngü (etkinlik diyagramı)

<!-- kaynak: çıkarım. Ana döngü için `flowchart TD`; ilk satırı `%% activity`. Karar düğümleri
`{...}`. Koddaki işlev/metot adlarını `ad()` ya da `Sinif.metot()` biçiminde yaz; doğrulayıcı
bunların kodda olmasını ister. -->

## 7. Dağıtım

<!-- kaynak: kod + çıkarım. Giriş noktaları ve dağıtım dosyaları koddan; C4 Seviye 2 (konteyner:
çalışan süreçler, veri depoları) ve nasıl kurulup çalıştırıldığı çıkarım. -->

<!-- gen:deployment -->
<!-- /gen:deployment -->

## 8. Kesişen kavramlar

<!-- kaynak: çıkarım. Hata yönetimi, kayıt (log), yapılandırma, güvenlik/izin, test yaklaşımı:
her biri 1-3 cümle ve örnek dosya yolu. -->

## 9. Mimari kararlar

<!-- kaynak: git + kullanıcı. Önemli kararlar (ADR biçimi kısa): karar · neden · tarih/commit.
"Neden" koddan çıkmaz; bilinmiyorsa kullanıcıya sor. -->

<!-- gen:git-decisions -->
<!-- /gen:git-decisions -->

## 10. Kalite gereksinimleri

<!-- kaynak: kullanıcı. 1. bölümdeki kalite hedefleri için 2-4 ölçülebilir senaryo
("X olduğunda sistem Y sürede Z yapar"). -->

## 11. Riskler ve teknik borç

<!-- kaynak: çıkarım + kullanıcı. Koddan görülen riskler (testsiz bileşen, büyük modül, TODO
yoğunluğu) ve ekibin bildiği borçlar. -->

<!-- gen:debt -->
<!-- /gen:debt -->

## 12. Sözlük

<!-- kaynak: kod + kullanıcı. Projede özel anlamı olan terimler (sınıf ve kavram adları); 0.3'teki
adaylardan rafine et. Anlamı koddan açık değilse `Açık soru:`. -->
