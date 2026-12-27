# openhood masaüstü — hedef arayüz tasarımı (v3)

Taslak: `index.html` (tek dosya, yazı tipleri gömülü, ağ isteği yok, derleme yok). Ekran görüntüleri: `ekranlar/screen-*.png`.
Önceki turlar: `v1/`, `v2/`. Tarih: 2026-12-15. Bu belge uygulayan kişinin (web arayüz + Electron kabuk) başvuru kaynağıdır.
Taslaktaki bütün sayılar sahtedir, karşılaştırma sonuçları ekranda "örnek veri" diye etiketlidir. Model adları,
katman adları, olay alanları ve eşikler gerçek koddan alındı.

**v2'den fark:** yapı aynı (Sade ve Kaput açık, ray, aşamalı açılım). Değişen tasarım dili: kendi yazı çifti, kendi
simge takımı, kama işareti, köşe ayracı, dik köşe. Ayrıca klasöre dayalı Görevler, yeni Çıktılar ekranı, kart hâlinde
Bağlantılar, genişliği kullanan Görünüm, "Seçili katman" paneli.

## 1. Marka

**Fikir: gösterge paneli.** openhood kaputu açıp makinenin içini gösterir. Arayüz de bir ölçü aletinin yüzü gibi
davranır: etiketler damgalı, sayılar gösterge rakamı, seçili şey vizörün köşe ayraçları içinde, harness araya
girdiğinde panelde kehribar bir lamba yanar. Süs yok: her çizgi bir şeyi ölçer ya da ayırır.

### Logo yönü

Yatay bir taban çizgisi (araç gövdesi) ve soldaki menteşeden kalkmış dolu bir kama (açık kaput). Kama kehribar,
çizgi metin rengi. Yazı işareti küçük harfle `openhood`, Martian Mono 600. Kama tek başına da kullanılır: uygulama
simgesi, favicon, harness işareti. Kaçınılacaklar: araba silueti, dişli, anahtar, parlama, gradyan.

### Yazı

| Rol | Aile | Neden |
|---|---|---|
| Etiket, sayı, kod, başlık, yazı işareti | **Martian Mono** (Evil Martians, OFL 1.1, değişken: genişlik 75–112,5, ağırlık 100–800) | Geniş, sağlam, mekanik bir eş aralıklı. Büyük harfli küçük etiketlerde makine plakası, rakamlarda gösterge okuması gibi durur. Genişlik ekseni sayesinde kodda %85'e daralır, yer yemez. Terminalden doğan ürünün sesi |
| Okuma metni ve arayüz | **Instrument Sans** (Rodrigo Fuenzalida, OFL 1.1, değişken: genişlik 75–100, ağırlık 400–700) | Dar ve net bir grotesk, uzun Türkçe metinde yorulmaz. Mono'nun sertliğini dengeler ama nötr sistem yazısı gibi kimliksiz değil |

İki aile de açık lisanslı ve Electron paketine gömülebilir. Taslakta latin ve latin-ext alt kümeleri base64 olarak
gömülü (toplam ~140 KB), Türkçe harfler tam. Kural: **ölçülen her şey mono** (süre, token, tutar, adım no, yol,
model adı), **anlatılan her şey sans**. Vurgu boyutla değil ağırlıkla (400 / 600).

Beş boyut: 10 etiket (büyük harf, 0,1em aralık) · 11 sayı ve kod · 13 arayüz · 14,5 okuma (satır 1,66) · 19 sayfa
başlığı ve büyük sayı.

### Renk rolleri

Yeni marka paleti **"hood"**: sıcak grafit zemin, kırık beyaz metin. `cli/themes.py: PALETTES`'e yeni varsayılan
olarak eklenir (tek kaynak ve `test_themes.py` kontrast eşiği aynen geçerli). Masaüstünde tek görünüm var: bu palet, koyu ve açık hâliyle (`themes.py: DESKTOP_PALETTES`, ürün sahibi kararı 2026-12-27). Öteki temalar yalnız terminalde.

| Rol | Değer | Kullanım |
|---|---|---|
| `harness` | `#f0a23b` kehribar | yalnız kama, harness çubukları ve logo. Gösterge lambası: harness araya girdi |
| `primary` | `#62b6e8` mavi | sen: seçim ayracı, odak, birincil düğme, canlı adım |
| `success` | `#2aa67f` | geçti, kalıyor, bağlı |
| `error` | `#ec6a4c` | hata, geri alınacak, reddedilir |
| `warning` | `#e3cf4a` | yalnız "seni bekliyor" ve "örnek veri" |
| nötrler | zemin `#141513`, yüzey `#1c1d1a`, metin `#eae8e0`, soluk `#98968b`, çizgi `#33342e` | model ve her şeyin geri kalanı |

Türetilenler (`color-mix`): `--bay` (zemin + %40 siyah: kenar çubuğu, şerit, ray), `--surface-2/3`, `--text-2`,
`--model` (şeritte modelin payı), `--accent-wash`, `--harness-wash`, `--okt`. Üç ses kuralı sürüyor: nötr = model,
kehribar kama = harness, mavi = sen. Aynı anda ekranda en çok üç renk.

### Biçim dili

- **Dik köşe.** Paneller ve bloklar 0, düğme ve giriş 2 px. Yuvarlak kart, hap biçimli rozet, daire yok (tek daire
  dönen bekleme simgesi).
- **Kutu yerine çizgi ve zemin.** Bloğu çerçeve değil zemin tonu ayırır. Bölümü tek kılcal çizgi ayırır. Giriş
  alanları çerçevesiz, altında 1,5 px çizgi (odakta mavi).
- **Kama ◢** harness'ın işareti: 9 px dik üçgen, dik açısı sağ altta. Rayda satır başı, şeritte işaret, sohbette iz,
  başlıkta ("Danışmanın önerisi"), Wilson grafiğinde "açık" kolu.
- **Köşe ayracı ⌜ ⌟** seçili ve dikkat isteyen şeyin çerçevesi: dört köşede 9 px L. Açık ray satırı, seçili şerit
  sütunu, seçili katman, seçili dosya, izin ve soru kartı, seçili tema, seçili çıktı. Dolu kenarlık yerine geçer.
- **Etiket + cetvel çizgisi** bölüm başlığıdır: mono büyük harf etiket, sağa uzanan kılcal çizgi.
- **Kare lamba ■ □** durum göstergesi: dolu açık/bağlı/kalıyor, boş kapalı/bağlı değil, yanıp sönen canlı.
- **Cetvel** adım şerididir: taban çizgisi, adım başına çentik, beşte bir uzun çentik, kamalar cetvelin üstünde.
- **Antet** çıktı kartının altıdır: teknik resim paftası gibi üstte çizim alanı, altta ad, tür, tarih, klasör, görev.
- **Kaydırmalı anahtar**: dikdörtgen yuva, kare topuz, açıkken topuz mavi.

### Hareket

Sakin ve mekanik, yaylanma yok. Şerit açılırken satırlar 180 ms'de 5 px yukarıdan iner. Çekmece 180 ms'de sağdan
kayar. Canlı lamba 1,4 sn'de söner yanar. Anahtar topuzu 140 ms. Başka hareket yok. `prefers-reduced-motion` ve
"Hareketi azalt" hepsini durdurur.

## 2. Simge takımı

`index.html` içindeki `<symbol>` takımı openhood'a aittir, hazır bir kütüphaneden değildir. Kurallar: 16 px ızgara,
1,5 px çizgi, **kare uç, gönye birleşim**, yalnız dik ve 45° çizgi, eğri yok. Dolgu yalnız 1,5–3 px kare "perçin"de.
Çizgiler yarım piksele oturur (x,75 / x,25) ki 1× ekranda net dursun.

| Simge | Çizim | Kullanım |
|---|---|---|
| `i-tasks` | üç çentikli cetvel satırı | Görevler |
| `i-out` | antetli pafta | Çıktılar |
| `i-layers` | üst üste üç çatı | Katmanlar |
| `i-set` | kare topuzlu iki sürgü | Ayarlar |
| `i-cwd`, `i-folder`, `i-swap` | saplı kare, dik klasör, iki yönlü ok | çalışma klasörü, klasör, değiştir |
| `i-read` | köşesi kesik sayfa | oku |
| `i-write` | köşeli kalem | düzenle |
| `i-exec` | istem işareti ve alt çizgi | çalıştır |
| `i-find` | kare nişangâh | ara, keşif |
| `i-agent` | ana hattan ayrılan kutu | alt ajan |
| `i-plan` | iki onay, iki satır | plan |
| `i-lock` | kare kilit | izin |
| `i-flag`, `i-back` | bayrak, köşeli dönüş oku | geri alma noktası, geri al |
| `i-view` | vizör ayraçları ve nokta | model ne gördü |
| `i-diff`, `i-q`, `i-model`, `i-open` | ikiye bölünmüş pano, kare soru, yonga, dışa ok | inceleme, soru, model, aç |
| `i-check`, `i-x`, `i-stop`, `i-plus`, `i-chev`, `i-chevr`, `i-send` | temel işaretler | durum ve yön |

Yeni simge eklerken aynı kurallarla çizilir, `cli/glyphs.py`'deki karşılığıyla birlikte tanımlanır.

**Sağlayıcı işaretleri** (`p-openai`, `p-anthropic`, `p-openrouter`, `p-deepseek`, `p-opencode`, `p-opencode-go`,
`p-ollama`, `p-lmstudio`) taslak için sadeleştirilmiş çizimlerdir. **Gerçek sürümde her sağlayıcının resmi marka
dosyası, kendi marka kılavuzuna uygun biçimde (boşluk payı, tek renk sürümü, en küçük boyut) kullanılır.** Kılavuzu
tek renk kullanıma izin vermeyen sağlayıcıda işaret kendi rengiyle, nötr kare zeminde durur.

## 3. Ses

openhood sakin bir usta gibi konuşur: ne yaptığını söyler, övünmez, özür dilemez, sevinmez. Kısa, düz, ölçülü.
Niş tarafı kelime oyununda değil kesinlikte: sayı verir, kaynağını yazar.

Kurallar:
1. İlk kelime iş ya da nesne. Özne üç kişi: **sen** (kullanıcı), **model** birinci tekil konuşur ("bakıyorum"),
   **harness** edilgen ve geçmiş zaman ("özetlendi", "nota çevrildi", "soruldu").
2. Türkçesi varsa Türkçe. Ürün adları ve kod adları olduğu gibi kalır (`skill`, `token`, `AGENTS.md`, model adları).
3. Düğme ne olacaksa onu söyler, sonucu belirsizse sonucu yazar ("Kalsın", "Geri al", "Buraya dön").
4. Ünlem, emoji, "lütfen", "maalesef", "harika", "hata oluştu", üç nokta ile bekletme yok.
5. Sayı varsa yazıyla tahmin yok: "biraz" değil "9 bin token". Tahminse etiketi yanında: `[tahmin]`.
6. Bir kavram tek kelime: görev, adım, katman, izin, klasör, çıktı, geri alma noktası. "Proje" yalnız anlatımda,
   arayüzde **çalışma klasörü**.
7. Boş durum ne olacağını söyler, yönlendirir, espri yapmaz.

| Böyle değil | Böyle |
|---|---|
| Kabul edilenleri commit et | Kalanları depoya işle |
| Kabul / Reddet (değişiklik zaten diskte) | Kalsın / Geri al |
| Context compaction tetiklendi | Bağlam özetlendi · 171 → 24 bin token |
| Hata oluştu! Komut başarısız oldu | 3 kez 1 koduyla bitti |
| Harika, tüm testler başarıyla geçti | 1.412 test geçti |
| Lütfen bekleyin… | çalışıyor · 12 sn |
| Emin misiniz? | Geri aldığın değişiklik diskte görev öncesi hâline döner |
| Harness 12 müdahale gerçekleştirdi | Harness neye karıştı · 12 kez |
| Ne yapalım? | Bu klasörde yapılacak işi yaz |
| Henüz hiçbir şey yok, hadi başlayalım | Seçili katman yok. Soldan bir satıra tıkla |
| Reddet (izin kartında) | Verme |
| Proje dizini | Çalışma klasörü |
| Artifacts | Çıktılar |
| İncelemeni bekliyor | Bakmanı bekliyor |

Sabit sözlük: Sade, Kaput açık, Adım şeridi, Harness neye karıştı, Model ne gördü, Kalsın, Geri al, Depoya işle,
Buraya dön, Çalışma klasörü, Çıktılar, Seçili katman, Her yazmayı sor, Sormadan çalış. Hepsi `cli/copy.py`'ye girer.

## 4. İlkeler

1. **Ekran başına tek odak.** Çalışma alanında sohbet, sonra ray. İncelemede diff. Katmanlar'da anahtar listesi,
   sonra seçili katman. Görevler'de çalışma klasörü ve yazma kutusu. Çıktılar'da paftalar.
2. **Aşamalı açılım.** Her bilgi önce tek satır, ayrıntı tıklayınca yerinde (bölüm 6).
3. **Her araya giriş üç soruya cevap verir:** ne yaptı (satır), neden ve etkisi (açılınca).
4. **Anlam yalnız renkte değil.** Kama biçimiyle, lamba dolu/boş hâliyle, diff `+ −` ile, bağlam çubuğu dokuyla ayrılır.
5. **Kontrol olmayan ayar olmaz.**
6. **Sığıyorsa kaydırma yok.** 1920×1080'de yalnız sohbet, diff ve görev listesi kayar. Katmanlar iki sütunda,
   Kaput açık rayı iki sütunda, temalar üç sütunda tam sığar.

## 5. Sade ve Kaput açık

Başlık çubuğunda kaydırmalı anahtar: **Sade ▪ Kaput açık** (`Ctrl K`). Yalnız çalışma alanında görünür.

| | Sade (varsayılan) | Kaput açık (gösterim, jüri) |
|---|---|---|
| Adım şeridi | tek cetvel çizgisi: çentikler ve kamalar | açık: model süresi, araç, bağlam eğrisi, katman satırları |
| Ray | 384 px, yalnız "Harness neye karıştı" listesi | 880 px, iki sütun: solda liste (tamamı görünür), sağda dört bölüm |
| Bağlam, modeller, maliyet, geri alma | rayın altında dört küçük gösterge, tıklayınca açılır pencere | rayda açık bölüm |
| Sohbette adım numarası | üstüne gelince | hep görünür |

İki kip aynı bileşenleri kullanır. ≤1700 px'te Kaput açık rayı tek sütuna iner ve kayar.

## 6. Açılım kuralları

| Tek satır hâli | Tıklayınca | Nerede |
|---|---|---|
| Ray satırı: ◢ katman adı · tek ifade etki · adım no | Neden, Etki, yazan model ve tutarı, bağlam önce/sonra çubuğu, "Model ne gördü" | yerinde, köşe ayracı içinde. Aynı anda tek satır açık |
| Göstergeler: BAĞLAM · MODEL · TUTAR · GERİ ALMA | ilgili bölüm | göstergelerin üstünde açılır pencere. Tek pencere, dışına tıklayınca ya da `Esc` ile kapanır |
| İnce şerit | tam şerit | yerinde |
| Şeritte adım ya da kama | sohbet o adıma gider, raydaki satır açılır | "Canlıya dön" sohbet başlığında belirir |
| Sohbette araç satırı | okunan dosyalar, küçük diff | yerinde |
| Sohbette kama satırı ya da özet kesiği | raydaki aynı satır | ray |
| "Model ne gördü" | o adımda modele giden her şey | sağdan çekmece |
| Bağlantı kartı: "Anahtar gir" | anahtar alanı + Kaydet | kartın içinde |
| Katman satırı | ne yaptığı, ölçülen etkisi | sağdaki "Seçili katman" paneli. Aynı satıra yeniden tıklamak seçimi kaldırır, panel boş durumunu gösterir |

Sohbette yalnız akışı değiştiren araya girişler iz bırakır (döngü koruması uyarısı, bağlam özeti kesiği, izin ve
soru kartı). Budama, uzun çıktı, model rolü yalnız rayda.

## 7. Yerleşim ızgarası

| Bölge | 1920 px | ≤1700 px |
|---|---|---|
| Başlık çubuğu | 44 px (Electron'da çerçevesiz, boş alan sürüklenir) | aynı |
| Kenar çubuğu | 264 px. Üstte **çalışma klasörü plakası** (ad + yol), Yeni görev, Görevler, Çıktılar, Katmanlar, üç kısa grup, altta Ayarlar | 224 px |
| Adım şeridi | ince 28 px, açık ~215 px. Etiket sütunu 176 px + adım başına esnek sütun | etiket 150 px |
| Kabin (sohbet) | kalan genişlik, okuma sütunu en çok 780 px | aynı |
| Ray | Sade 384, Kaput açık 880 (372 liste + bölümler) | 324 / 452, tek sütun |
| İnceleme | 270 dosya / esnek diff / 350 özet | 220 / esnek / 290 |
| Katmanlar | iki sütun katman listesi / 500 seçili katman | tek sütun / 380 |
| Ayarlar | 210 gezinme / içerik en çok 1280: model ve izinler iki sütun, bağlantılar 3×3 kart, temalar 3×3 | iki sütun |
| Görevler | ortalı 1040: klasör plakası, yazma kutusu, bu klasörün görevleri, diğer klasörler | aynı |
| Çıktılar | dört sütun pafta | üç sütun |

Boşluk birimi 4 px. Derinlik üç kat: `--bay` < `--bg` < `--surface`. Gölge yalnız yüzen öğede (açılır pencere,
çekmece, bekleyen değişiklik çubuğu).

## 8. Bileşenler

Kabuk: başlık çubuğu, çalışma klasörü plakası, kenar çubuğu satırı (seçilide solda 2 px mavi çizgi), sekme (alt çizgili).
Sohbet: kullanıcı bloğu (sağ kenarı mavi), model metni, düşünce satırı, araç satırı, açılan blok (dosya listesi, küçük
diff, komut çıktısı, plan), kama satırı, özet kesiği (çentikli çizgi), izin kartı, soru kartı, mesaj kutusu.
Ray: araya giriş satırı (kapalı / açık), gösterge dörtlüsü, açılır pencere, bölüm (bağlam ölçeri + içerik çubuğu +
gösterge, rol satırı, kota çubuğu, geri alma satırı), çekmece.
Adım şeridi: çentik, sütun, model çubuğu, araç simgesi, bağlam eğrisi, kama.
Ortak: düğme (birincil, ikincil, hayalet), sekme, kaydırmalı anahtar, etiket (lambalı), kaynak etiketi, tuş ipucu,
köşe ayracı, etiket + cetvel başlığı, **adım çizgisi** (görevin parmak izi: çizgi adım, uzun kehribar harness,
turuncu hata).
İnceleme: dosya satırı (kare durum), parça + Geri al / Kalsın, diff satırı, katman etki satırı, alt eylem çubuğu.
Katmanlar: paket sekmesi, katman satırı, seçili katman paneli (boş durum, Wilson aralığı, ölçü tablosu, hüküm cümlesi,
koşu çifti, komut), aşama tablosu, bekleyen değişiklik çubuğu.
Ayarlar: model seçici, danışman bloğu, izin kipi kartı, kural satırı, **bağlantı kartı** (işaret, ad, durum lambası,
plan ve kota, eylem), tema kartı, tercih anahtarı.
Görevler: klasör plakası, görev satırı, klasör satırı. Çıktılar: pafta (çizim alanı + antet), tür sekmesi, kapsam sekmesi.

## 9. Hangi paneli hangi veri besler

Aktarım: olaylar `core/events.py` sözleşmesiyle, `cli/web.py`'deki soket üstünden (izin ve soru cevabı aynı `asend`
protokolü), kayıtlı oturum `watch.py`'deki `/api/stream` ile. **YENİ** = çekirdekte bugün yok ya da arayüze açılmıyor.

### Çalışma alanı

| Parça | Veri |
|---|---|
| Durum etiketi, adım, süre | `TaskStarted` → `TaskFinished(reason, steps, duration_seconds)`. Bekleme `PermissionRequested` / `QuestionAsked` açıkken |
| Kullanıcı mesajı | `TaskStarted.task`, `images`. Araya girme `Steered` (`Agent.steer()`) |
| Model metni, düşünce | `ModelTextDelta`, `ModelReasoningDelta`, kapanış `ModelReplied.text / reasoning` |
| Araç satırı ve açılan blok | `ToolStarted(call, category, summary)` → `ToolFinished(outcome, duration_seconds, details, result.is_error, full_content)`. Gruplama `cli/tool_rows.py` |
| Plan | `update_plan` aracının `ToolFinished.details` adımları |
| Alt ajan | `agent` aracının `ToolFinished`'i, maliyet `SubagentResult.total_cost_usd`. Canlı ilerleme **YENİ** |
| İzin kartı | `PermissionRequested(call, summary)`, "oturumda hep" `PermissionManager.grant()`. Kararın kaydı **YENİ** (`PermissionResolved`) |
| Soru kartı | `QuestionAsked(question, options, guided)`. `PromptRefined` aynı kartın üç seçenekli hâli |
| Ray satırı | `HarnessIntervened(step, layer, action, summary, data)`. Katman adı `copy.LAYER_TITLES`. Tek ifade etki **YENİ**: `data.effect` ya da copy.py'de katman başına kalıp |
| Ray satırı açılınca | yapılandırılmış "Neden / Etki" bugün yalnız `model_roles`'ta. Diğer katmanlara `data = {trigger, threshold, before, after}` **YENİ**. Özet için `ContextCompacted(trigger, tokens_before, tokens_after, duration_seconds, cost_usd, provider, model)` var |
| Göstergeler | bağlam: son `ModelReplied.usage` ÷ `ModelInfo.context_window`. Model: `ModelReplied.provider/model` + `ContextCompacted.model` + alt ajan. Tutar: `cost_usd` toplamı. Geri alma: `HarnessIntervened(layer="checkpoint")` sayısı |
| Bağlam bölümü | `ContextAssembled(step).messages + tools`, `TaskStarted.instructions` (`SectionInfo`). Tür ve "kim koydu" dökümü için saf işlev **YENİ**: `context_breakdown(ContextAssembled)`. Eşikler `core/pruning.py` (60 bin), `core/compaction.py` (%85) |
| Modeller bölümü | ana: `TaskStarted.provider / model / effort`. Yan işler: `HarnessIntervened(layer="model_roles").data` |
| Maliyet ve kota | `ModelReplied.cost_usd`, önbellek payı `usage.cached_tokens / input_tokens`, kota `ChatSession.limits()` → `LimitWindow`. Arayüze itme **YENİ** |
| Geri alma noktaları | `Checkpoints.changes()`, `undo()`. Listeden rastgele noktaya dönmek **YENİ** |
| Model ne gördü | `ContextAssembled(step)`. Kayıttan okurken `read_session` `reused` alanını açar |
| Şerit | sütun `ModelStarted.step`, süre `ModelReplied.duration_seconds`, araç `ToolStarted.category`, bağlam adım başına `usage`, kama `HarnessIntervened` |

### İnceleme

| Parça | Veri |
|---|---|
| Dosya listesi, diff | `Checkpoints.changes()` → `FileChange`. Dosyayı geri al `Checkpoints.revert(path)`. Mantık `cli/desktop/review.py`'den taşınır |
| Parça bazında Kalsın / Geri al | **YENİ** (ters yama) |
| Parça başına açıklama | **YENİ** (modelin son mesajından ya da ucuz kademede tek çağrı. Yoksa satır gizlenir) |
| Doğrulama satırı | `exec` araçlarının `ToolFinished.details` çıkış kodu. Komutu test/lint/tip diye sınıflamak **YENİ** |
| Harness'ın payı | `HarnessIntervened` katmana göre sayım, token farkı `ContextCompacted` ve budama raporu |
| Depoya işle | **YENİ** (kullanıcı onayıyla projenin git'ine) |

### Katmanlar

| Parça | Veri |
|---|---|
| Paket sekmesi | `anatomy.PRESETS` (raw, files, bash, full) |
| Özet cümlesi | `layer_menu.build_menu()` (`is_default`, farklar) |
| Katman satırı | `LayerRow(title, detail, long, on, default_on, differs, effect)`. Varsayılandan farklıysa mavi lamba |
| Bekleyen değişiklik çubuğu | `layer_menu.layer_changes(before, after)` |
| Seçili katman: karşılaştırma | `harness eval` → `results.jsonl` → `evaluation.summarize()` (`VariantSummary`: Wilson %95). Koşu çifti `runs/<varyant>/<görev>-r<n>.jsonl` |
| "Son 30 görevde N kez", hüküm cümlesi, "Karşılaştırmayı koş" | **YENİ** |
| Mimari rehber | `core/design_guide.py` S0–S6, canlı aşama `HarnessIntervened(layer="design_guide")` |

Grup sırası isteğin yolunu izler: Talimat → Bağlam → Araçlar → Güvenlik ağları → Deney. `layer_menu.GROUPS` bu
sıraya çekilmeli.

### Ayarlar

| Parça | Veri |
|---|---|
| Ana model, düşünme | sağlayıcı model listesi (`ModelInfo`), `/effort` seviyeleri |
| Danışman | `core/advisor.advise()` → `Advice(leader, roles, excluded, hard, peak)`, düğme `apply` |
| İzin kipi | `PermissionMode`: `default` ve `bypassPermissions`. Arayüzde yalnız bu ikisi |
| "Bu kipte ne olur" | `PermissionManager.policy()` kuralının okunur hâli |
| Oturumda verilen izinler | `_always_allowed`. Listeleme, kullanım sayısı ve geri çekme **YENİ** |
| Bağlantı kartı | `llm/providers.PROVIDERS` (dokuz sağlayıcı), durum ve plan kimlik deposundan, kota `llm/limits.py`. Giriş ve anahtar akışı `/connect`'te var, arayüz ucu **YENİ**. OpenRouter'da tarayıcıdan giriş varsayımdır |
| Temalar | `themes.web_themes_json()` + yeni `hood` paleti |

**Arayüzde olmayan, ileride düşünülen (YENİ):** üçüncü izin kipi "Proje içinde serbest" ve araç türüne göre izin ayarı.

### Görevler ve çalışma klasörü

| Parça | Veri |
|---|---|
| Çalışma klasörü plakası | uygulamanın açıldığı klasör, `TaskStarted.root`. Dal `.git/HEAD` (`cli/statusline.py`), değişik dosya sayısı `git status` |
| Klasör değiştir, diğer klasörler | `cli/desktop/projects.py` (son kullanılan klasörler). Klasör başına görev sayısı ve son tarih için sayım **YENİ** |
| Görev satırı | oturum listesi (`/api/sessions`, `cli/desktop/tasks.py`) `root`'a göre süzülür, `TaskStarted.task`, `TaskFinished` |
| Adım çizgisi | görev başına adım sayısı, harness ve hata adımları. Hızlı çizim için küçük dizin **YENİ** |

### Çıktılar

| Parça | Veri |
|---|---|
| Çıktı dizini | **YENİ**: `~/.openhood/outputs.jsonl` gibi tek kayıt. Her satır: klasör (`root`), yol, tür, başlık, tarih, üreten görev (oturum kimliği) |
| Mimari doküman, UML, grafik, rapor | `architecture-docs` skill'i: `docs/architecture/README.md`, `archdoc.py render [--pdf]`. `design_guide` S6 bittiğinde dizine yazar |
| Görev sonrası inceleme | `cli/inspector.py` raporu |
| Deney raporu | `harness eval --report` çıktısı (`~/.harness/evals/<zaman>-<hex>/`) |
| Bağımlılık dökümü | `/deps` çıktısı |
| Diğer dosyalar | görevin `write_file` ile yazdığı `.html .svg .pdf .md` dosyaları: `ToolFinished` kaydından türetilir, tür uzantıdan tahmin edilir **YENİ** |
| Önizleme çizimi | türe göre sabit şema çizim (taslaktaki gibi). Gerçek küçük resim sonraki iş |

## 10. Gezinme ve taslak bayrakları

`#görünüm/bayrak/bayrak…` — görünümler `workspace`, `review`, `outputs`, `layers`, `settings`, `home`.
Çalışma alanı: `hood`, `strip`, `open`, `pop-ctx | pop-models | pop-cost | pop-cp`, `perm | ask`, tema adı (`light`, `paper`…).
Diğerleri: `settings/model|perm|conn|look`, `layers/<katman adı>`, `layers/none`, `outputs/all`.
Başlıktaki "taslak" düğmesi yalnız taslağa aittir. Görevler'de "Klasör değiştir" taslakta sıradaki klasöre geçer.
Kısayollar: `Ctrl K` Sade/Kaput açık, `Ctrl ,` ayarlar, şeritte `← →`, izin kartında `E / O / R`, soruda `1 2 3`,
`Esc` açılır pencereyi ve çekmeceyi kapatır.

## 11. Erişilebilirlik

- Kontrast: metin renkleri paletten, `test_themes.py` eşiği 4,5:1. `hood` paletinde bütün metin renkleri zemin ve yüzey üstünde en az 5,4:1 (soluk metin 5,7:1).
  `--muted` yalnız `--bay`, `--bg`, `--surface` üstünde.
- Odak: 1,5 px mavi çizgi, 3 px açıklıkla, dik köşe. Şerit sütunları, kamalar, ray satırları ve göstergeler gerçek
  düğmedir (`aria-label`, `aria-expanded`, `aria-pressed`).
- Durum lambalarının yanında her zaman yazı var. Dosya durum karelerinin ekran okuyucu metni var.
- Açılır pencere `role="dialog"`, `Esc` ile kapanır.

## 12. Uygularken

- Yazı tipleri pakete gömülür (`woff2`, OFL lisans dosyalarıyla). Sistem yazısına düşmek kimliği bozar.
- Renk yalnız `themes.py` (`hood` paleti eklenir), simge karşılıkları `glyphs.py`, metin `copy.py`.
- Köşe ayracı tek sınıf (`.bk`, sekiz arka plan çizgisi), kama tek sınıf (`.wd`, `clip-path`). İkisi de token rengi alır.
- Arayüz hesap yapmaz: token dökümü, kota, kapasite, hüküm çekirdekte saf işlevdir.
- Sıra önerisi: (1) kabuk + yazı + simge + sohbet + ray listesi, (2) satırın yerinde açılması + göstergeler,
  (3) ince şerit, (4) Kaput açık, (5) inceleme, (6) görevler ve çalışma klasörü, (7) katmanlar, (8) ayarlar, (9) çıktılar.
  İlk dördü jüri gösterimi için yeter.
