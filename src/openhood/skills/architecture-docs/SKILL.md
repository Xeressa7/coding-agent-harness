---
name: architecture-docs
description: Projenin mimari dokümanını (arc42 + yeni gelen turu + UML diyagramları) koddan çıkarır ya da günceller; bilineni yerleştirir, bilinmeyeni kullanıcıya sorar. "UML/mimari diyagram çıkar", "proje dokümanı yaz", "yeni gelen projeyi anlasın" isteklerinde kullan.
---

# Proje dokümanı (arc42 + UML + C4)

Amaç: projeye yeni gelen birinin okuyup projeyi anlayacağı, **kodla güncel** bir mimari doküman.
Okuyucu yeni gelen: önce "ne yapar, nereden başlarım, ana akış ne" sorularını cevapla (0. bölüm
turu), ayrıntıyı sonra ver. Terimi ilk geçtiği yerde açıkla; kısa yaz.
Doküman varsayılan olarak `docs/architecture/README.md`'dir (kullanıcı başka yer söylerse orası).

Dört tür bilgi vardır; her cümlenin sonunda kaynağı yazılır:
- **(kod)** — betiğin koddan çıkardığı. `<!-- gen:… -->` blokları içindedir; ona elle dokunma.
- **(çıkarım)** — sen kodu okuyarak yazdın; doğrulanmadı.
- **(kullanıcı, YYYY-AA-GG)** — bu oturumda kullanıcı söyledi. Sonraki güncellemelerde **asla
  silme ya da değiştirme**; çelişki görürsen kullanıcıya sor.
- **(belge: yol)** — projedeki bir notta, README'de ya da karar kaydında yazıyor (ör.
  `(belge: .memory/decisions/dil-python.md)`). Kullanıcıya sorulmuş sayılmaz.

Bilmediğin şeyi uydurma: `Açık soru: …` satırı yaz.

Betik: bu skill'in klasöründe `scripts/archdoc.py` (yalnız standart kütüphane). Aşağıda `M`
onun mutlak yolu; Windows'ta `python3` yerine `python`. **Bütün komutları proje dizininde
(çalışma dizini) çalıştır**; skill klasörü harness'ın kendi kurulumudur, proje değildir.

## Rehberli kip (`design_guide` katmanı)

Katman açıksa aşamaları harness yürütür: komutları (`facts`, `type`, `write`, `check`, `render`)
o çalıştırır, sana `[design_guide Sx]` ile başlayan istemler gelir. O zaman **yalnız o aşamanın
işini yap**; shell yoktur, yalnız `docs/architecture/README.md` yazılabilir, izin verilmeyen aracı
deneme. Aşamalar: S1 hikâye kartı (yalnız oku; cevabın yalnız `HİKÂYE KARTI`), S2 görüşme
(`[konu]` önekli `ask_user`; cevapsızı `Açık soru:` yaz, tahmini cevap sayma), S4 doldurma,
S5 düzeltme. Her paragraf, madde ve tablo satırı tek kaynak etiketiyle biter; `(kullanıcı, …)`
yalnız görüşme defterinde cevabı olana yazılır; ölçüsüz kalite hedefi, kaynaksız gerekçe ve
olmayan `(belge: …)` yolu yazılmaz. `gen` bloklarına (görüşme tablosu dahil) dokunma. Aşağıdaki
akış rehbersiz çalışma içindir.

## Akış

1. **Olguları al.** `python3 M facts .` — bileşenler, bağımlılıklar, sınıflar, giriş noktaları,
   dağıtım dosyaları, dış paketler, son commit'ler. Bunu okumadan yazmaya başlama.
2. **Dokümanı kur ya da yenile.** `python3 M write docs/architecture/README.md .` — dosya yoksa arc42
   şablonundan kurulur; varsa yalnız `gen` blokları yenilenir, geri kalan olduğu gibi kalır.
3. **Dokümanı oku.** Her bölümün başındaki `<!-- kaynak: … -->` ipucu neyin nereden geleceğini
   söyler. Bölümleri üçe ayır: koddan dolu, senin çıkarabileceğin, kullanıcıya sorulacak.
4. **Çıkarımları yaz** (Bu doküman hakkında, bölüm 3, 4, 5 açıklamaları ve 5.4, 6, 7, 8, 11). Önce ilgili dosyaları oku;
   en çok bağımlılık alan bileşenlerden ve giriş noktasından başla. Her bileşene tek cümle
   sorumluluk. Diyagram kuralları:
   - Bölüm 0.2 (**ana akış tek resimde**): birincil kullanım senaryosu için TEK `sequenceDiagram`,
     kullanıcıdan giriş noktasına ve çekirdek döngüye kadar; altına 3-5 cümle. 0.1 (okuma sırası)
     ve 0.3 (sözlük adayları; sınıflar ile README/AGENTS/docs'ta ≥2 kez geçen `(belge)` terimleri)
     koddan gelir; 0.3'ü doğrulayıp anlamlarıyla 12. bölüme yaz. 0.1'de okuma sırası fan-in ve
     giriş noktasına yakınlığa göre sıralanır, çok modül bağlayan yerler ayrı "Bağlantı
     merkezleri" listesindedir. 0.4 (çalıştır ve test et) koddan gelir; komut yoksa `Açık soru:`.
     0.5 (ilk değişiklik nerede) sana kalır: 2-4 madde, dosya yolu ve testinin yoluyla.
   - Bölüm 3: C4 Seviye 1 (`flowchart`): sistem tek kutu, etrafında kullanıcılar ve dış
     sistemler. Dış sistem adaylarını `external-packages` bloğu verir (ör. `httpx` → bir HTTP API).
     Altına dış arayüz tablosu: `Arayüz | Karşı taraf | Protokol/biçim | Yön`.
   - Bu doküman hakkında: `(doldur)` yazan Amaç ve Kapsam'ı yaz; paydaş tablosuna projeye özgü
     satırlar ekle (Paydaş | Kaygı | Bölüm | Gösterim; varsayılan satırlar kalsın). Gösterim
     açıklaması tablosunu bozma, kullandığın diyagram türü yoksa satırı sil.
   - Bölüm 6.1: en önemli 1-3 akış için `sequenceDiagram`. Katılımcı adları **koddaki** sınıf ya
     da modül adı olsun (`participant Agent`); dış aktör `actor Kullanici`. Her ok gerçek bir
     çağrıya dayansın: emin değilsen kodu oku. `ad()` biçimli etiketin metodu çağrılan sınıfta
     olmalı; arayan modül çağırılanı import etmeli (`check` ikisini de denetler). Yalnız ters
     yönde import varsa ok geri dönüş (kesikli `-->>`) olmalı; dolaylı çağrıyı gerçek yoluyla çiz.
     Kodda gerçekten varsa `loop` (döngü) ve `alt`/`opt` (dallanma) bloklarını kullan; önemli
     çağrıların dönüş mesajını kesikli okla göster (`B-->>A: sonuç`).
   - Bölüm 6.2: ana döngünün etkinlik diyagramı: `flowchart TD`, ilk satır `%% activity`, karar
     düğümleri `{...}`. Koddaki adları `ad()`, `Sinif.metot()` ya da `modul.islev()` yaz; `check`
     varlığını ister (yazım hatası hata; `asyncio.` gibi kütüphane çağrıları yalnız not düşer).
     Başlangıç ve bitiş düğümü koyma isteğe bağlı değil: kodda gerçek bir başlangıç (giriş
     işlevi) ve bitiş (dönüş, çıkış, hata) varsa `([Başlangıç])` / `([Bitiş])` yuvarlak düğümleriyle göster;
     uydurma bitiş ekleme.
   - Paket bağımlılık grafiği (5.1), modül bağımlılıkları (5.2; arc42 yapı taşı seviye 1, C4
     değildir) ve sınıf (5.3) diyagramları koddan gelir: elle çizme. 5.4 (C4 Seviye 2
     konteynerler: süreçler, veri depoları) senin çizdiğin `flowchart`tır. Sınıf
     diyagramında `<|--` kalıtım, `*--` bileşim, `-->` ilişkidir; büyükse en çok başvurulanlar
     gösterilir, gerisi listelenir. 5.3 genel bakış diyagramıyla açılır (en çok başvurulan ~12
     sınıf); veri sınıfları (dataclass, Enum…) kutu yerine altta alan sayısıyla listelenir.
   - Bölüm 7: dağıtım ve altyapı: düğümler (makine, kapsayıcı, servis) ve yapı taşlarının
     hangi düğümde çalıştığı (`Yapı taşı | Düğüm | Not` tablosu); konteyner çizimi 5.4'tedir.
5. **Kullanıcıya sor.** Bölüm 1, 2 (organizasyon kısıtları), 9 (kararların nedeni), 10 ve 12'de
   koddan çıkmayanları sor. Cevapları şablondaki tablolara yaz; bilinmeyen hücre `Açık soru: …`:
   - Bölüm 1 paydaşlar: `Rol | Beklenti | İletişim`.
   - Bölüm 9 kararlar (Nygard ADR): `Bağlam | Karar | Durum | Sonuçlar | Elenen alternatifler`;
     en az bir satırda Bağlam ve Karar dolu olmalı. `git-decisions` bloğu karar dosyalarını ve
     bağımlılık değişikliklerini verir; nedenini sen uydurma.
   - Bölüm 10: önce küçük kalite ağacı (madde listesi), sonra `Kalite | Kaynak/Uyaran | Ortam |
     Yanıt | Ölçü`; her satırda Ölçü dolu olmalı ya da `Açık soru:` yazılmalı.
   Kurallar:
   - En çok 7 soru, önem sırasıyla: sistemin amacı → paydaşlar → kalite hedefleri → kısıtlar →
     2-3 önemli kararın nedeni → bilinmeyen terimler.
   - `ask_user` aracı varsa her soruyu ayrı çağrıyla sor; koddan tahminin varsa seçenek olarak
     ver ("Kod `httpx` ile OpenAI API'sine gidiyor; amaç X mi?"). Koddan cevaplanabileni sorma.
   - Cevap gelirse kaynağıyla yaz: `(kullanıcı, 2026-11-29)`. "Bilmiyorum", "atla" ya da cevap
     yoksa: `Açık soru: …`.
   - Soru aracı yoksa soruları sonda tek listede ver, dokümana `Açık soru:` olarak yaz.
6. **Doğrula.** `python3 M check docs/architecture/README.md .` Çıktıdaki her `HATA`yı düzelt:
   - "kodda import yok", "import etmiyor", "`X()` yok", "kodda yok" → oku/adı sil ya da gerçek
     çağrı yolunu çiz; okları kod uydurmaz.
   - "ana akış `sequenceDiagram`ı yok" → 0.2'yi çiz ya da `Açık soru:` yaz.
   - "boş bölüm" → doldur ya da `Açık soru:` yaz.
   - "yer tutucu" → `(doldur)` yazan yeri doldur.
   - "ADR satırı" ya da "Ölçü" → bölüm 9 ve 10 tablolarını tamamla.
   - "bayat" ya da "blok farklı" → 2. adımı yeniden çalıştır.
   En çok iki tur; kalan hata varsa sonda söyle. `not:` satırları (koddan olmayan adlar) hata
   değildir ama listede kod adı sandığın bir şey varsa adı düzelt.
7. **Bitir.** Kısa rapor: doküman yolu, dolu bölümler, kaç `Açık soru` kaldı (en önemli 3'ü),
   doğrulama sonucu. Dokümanı commit etme; kullanıcı karar verir.
8. **Rapor.** `check` geçtikten sonra `python3 M render docs/architecture/README.md --pdf`
   (`--project AD` ile proje adı verilir). HTML'i dokümanın yanına yazar; yolunu (PDF üretildiyse
   onu da) kullanıcıya söyle. Diyagramlar CDN'den çizilir, rapor internet ister; çevrimdışıysa
   diyagram kaynağı metin olarak görünür. Tarayıcı yoksa `--pdf` uyarır, HTML yine üretilir.

## Güncelleme (doküman zaten varsa)

Kod değişti, doküman eskidi: 2. adımla blokları yenile, `check` çalıştır. Değişen bloklara
bakarak yalnız etkilenen çıkarımları güncelle; `(kullanıcı, …)` satırlarına dokunma. Yeni çıkan
bilinmeyenler için yalnız onları sor; eski `Açık soru`ları kullanıcı isterse yeniden sor.

Eski dokümanda `tour`, `glossary`, `packages` blokları yoksa `write` onları eklemez: şablondaki
0. bölümü ve 5.1'i dokümana elle taşı, sonra `write` çalıştır.

**Eski dokümanı yeni biçime taşıma.** `write` yeni bölümleri yalnız taze dokümana koyar, eskisinin
elle yazılmış metnine dokunmaz. Taşımak için `references/arc42-template.md`'den şunları elle kopyala:
"Bu doküman hakkında" bölümünü (başlık satırının altına), 5.2/5.1 başlık adlarını, 5.4'ü,
bölüm 1, 3, 9, 10'daki tablo iskeletlerini; sonra `write` ve `check` çalıştır. Taşımayan eski
doküman eskisi gibi geçer: bölüm 9/10 tablo denetimi yalnız "Bu doküman hakkında" bölümü olan
dokümanlarda zorunludur.

## Yapma

- `gen` bloklarının içini elle düzenleme (sonraki `write` siler; `check` hata verir).
- Kodda olmayan bileşen, sınıf ya da ok çizme; "olması gereken" mimariyi değil var olanı yaz.
- Bütün dosyaları okumaya çalışma: olgular + giriş noktası + en çok bağımlılık alan modüller yeter.
- Python dışı projede `facts` boş döner: yapıyı okuyarak çıkar ve bölüm 5'i **(çıkarım)** diye işaretle.
