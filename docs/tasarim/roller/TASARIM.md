# Kadro — rol ekranları

Taslak: `ekranlar.html` (tek dosya, ağ isteği yok; çizimler `kadro/`, yazı tipleri `desktop-ui/src/fonts/`).
Ekran görüntüleri: `ekranlar-v2/`. Tarih: 2026-12-27. Üretim kodu değil.
Marka, yazı, üslup ve köşe ayracı gibi biçimler `docs/tasarim/masaustu/DESIGN.md`'den gelir; bu belge yalnız farkı yazar.
`index.html` ve `ekranlar/` önceki turdur: çizgi maskotu reddedildi, yalnız akışları buraya taşındı.

Onay durumu: kadro, çizim dili ve kart görünümü (`kartlar.html`) ürün sahibince onaylı. İş başında A, Devir, Değiştir
ve küçük boy bu onaylı tabanın devamıdır, bakılmayı bekliyor. İş başında B ve C sınır deneyen önerilerdir.

## Kadro

Beş rol, beş hayvan, tek kırmızı eski araba. Her çizim arabanın başka bir yerini gösterir.

| Rol | Hayvan | Sahne | Leke | Dosya (koyu / açık) |
|---|---|---|---|---|
| Lider | karga | arabanın önünde, parmağıyla gösterir | mavi mürekkep, turuncu kalem | `lider-koyu2` / `lider-acik` |
| İşçi | karınca | arabanın altında, altı elinde alet | camgöbeği yağ, sarı bez | `isci-koyu2` / `isci-acik` |
| Araştırmacı | rakun | açık kaputta parçaları ayırır | yeşil damla | `arastirmaci-rakun-koyu` / `arastirmaci-rakun-acik` |
| Tasarımcı | bukalemun | taburede kapıyı boyar | mavi, sarı, yeşil boya | `tasarimci-koyu` / `tasarimci-acik` |
| Denetçi | baykuş | arka çamurlukta, elinde pano | mor mürekkep, kırmızı kalem | `denetci-koyu` / `denetci-acik` |

Çizimler taslakta tek yerde anılır: `ekranlar.html` içindeki `ROLES` tablosu (dosya adı, baş kırpımı, göz yeri).
Bir hayvanı değiştirmek o tabloda tek satırdır. Klasördeki diğer dosyalar denemedir.

## Çizim dili

- Tekinsiz ağaç baskı: kalın kontur, tarama dokusu, uzun uzuvlar, yarı kapalı ya da faltaşı gözler. Sevimli değil, sessiz.
- Karakter renksizdir. Koyu temada krem çizgi siyah zeminde, açık temada siyah çizgi kâğıtta. İki tema ayrı çizimdir,
  kompozisyon aynıdır.
- Her çizim 3:2, karakter solda, araba sağda ya da üstte, altta zemin çizgisi. Bu düzen kırpmayı ve yan yana dizmeyi sağlar.
- Reddedilenler: robot, karikatür usta, çizgi maskot, fotoğraf gerçekçiliği, rol başına renkli maskot.

## Renk kuralı

1. Çizimde renk yalnız üç yerde: kırmızı araba, karakterin üstündeki küçük lekeler, başka hiçbir şey.
2. Arayüz nötrdür. Mavi yalnız senin işaretin (birincil düğme, seçim, canlı lamba). Durum renkleri yalnız 8 px kare
   lambada ve yanındaki kelimede; alan boyamaz.
3. Kehribar kama yalnız harness'ın önerisinde (Devir'de "Önerilen", devralma satırı).
4. Çizimin zemini kartın zeminine karışır (koyu `lighten`, açık `multiply`). `contrast()` kâğıt dokusunu keser;
   açık temadaki sarımsı ek yeri böyle kalktı.

## Durumlar

Durumu önce karakter taşır, sonra lamba ve kelime söyler. Hepsi eldeki çizime CSS ile uygulanır, yeni çizim gerekmez.

| Durum | Karakter | CSS | Etiket |
|---|---|---|---|
| bekliyor | kontur: henüz basılmamış, araba da renksiz | `filter:url(#kontur-*)` (eşikle, aşındır, farkını al) | □ BEKLİYOR |
| çalışıyor | tam baskı, üstünde lamba yanar | zemin `radial-gradient` ile aydınlanır | ■ ÇALIŞIYOR (lamba 1,4 sn'de yanıp söner) |
| bitti | tam baskı, lamba söner | ek işlem yok | ✓ BİTTİ |
| takıldı | baskı yarıda kaldı: sol yarı basılı, sağ yarı kontur | iki kopya, `clip-path`, kesikte 1 px çizgi, kartta köşe ayracı | ■ TAKILDI |
| çağrılmadı | çizim yok, tek satır ve soluk 32 px baş | — | "Tasarımcı çağrılmadı: arayüz değişmiyor." |

Lider için ek kelimeler: YÖNETİYOR (çalışıyor gibi), SENİ BEKLİYOR (lamba açık, kart köşe ayraçlı), DURDU · KOTA DOLDU.
"Hareketi azalt" lambayı ve çekmece kaymasını durdurur; durum yine kelimeden okunur.

## Küçük boy

48 px (liste satırı, çekmece başlığı) ve 32 px (sohbet satırı, görev satırı, "çağrılmadı"). Ayrı dosya yok: aynı çizimden
baş kırpılır (`ROLES[rol].bas`: merkez ve genişlik). Kare, dik köşe, kendi küçük zemininde.
Küçük boyda kontur okunmaz, o yüzden durum sadeleşir: bekliyor soluk ve kesik çerçeveli, çalışıyor köşede mavi lamba,
takıldı köşede turuncu lamba, bitti düz.

## Ekranlar

| Ekran | Adres | Tek odak |
|---|---|---|
| Kadro | `#kadro`, `#kadro/kabul` | Lider üstte geniş, dört rol altta. Tek birincil düğme: "Kadroyu kabul et" |
| İş başında | `#is`, `#is/onay`, `#is/takildi`, `#is/devredildi`, `#is/bolunmedi` | Lider şeridi, altında parça kartları: kim, ne, durum, süre, tutar, tek satır sonuç |
| Devir | `#devir`, `#devir/bekle` | Kadro'daki lider kartı, tabelası değişiyor: üstü çizili eski model, altında önerilen. Karga aynı |
| Değiştir | `#degistir/<rol>` | Sağdan çekmece: uygun, uygun değil (tek cümle neden), ücretsiz katkı modelleri |
| Küçük boy | `#kucuk` | Beş baş, dört durum, sohbet ve liste içinde kullanım |

Bayraklar birleşir: `acik`, `dar` (900 px), İş başında için `b` ya da `c`. Üstteki siyah çubuk yalnız taslağa aittir.

Akış: görev başlamadan bölüşüm onaya gelir ("Böyle başla", "Bölmeden yap", "Lidere yaz", "Bu oturumda bir daha sorma").
Onayda dört parça konturdur, onaylayınca basılır. Aynı role aynı anda birden çok parça gidebilir (iki karınca yan yana).
Bölünmeyen görevde yalnız lider şeridi ve gerekçesi durur. Devir'de parçalar 48 px başlı satıra iner, çünkü odak karardadır.
900 px'te kenar çubuğu simgeye, kartlar 2×2'ye, çekmece tam genişliğe iner.

Sayılar örnektir ve her ekranda bir kez "örnek veri" diye etiketlidir; `kartlar.html`'deki kota sayıları hariç.
ChatGPT'de sayı yerine "kota okunamıyor" yazar. Modelin aldığı girdi (görsel, video, ses) dolu ve boş kareyle gösterilir.
GLM-5.3 yalnız metin alır; Go'da tasarımcı için GLM-5.3-Flash önerilir.

### İş başında için üç görünüm

| | Fikir | Durum nereden okunur | Risk |
|---|---|---|---|
| **A Kart** | Kadro ekranının aynısı, model yerine parça yazar | karakterin baskısı + lamba | En güvenlisi. 8'den çok parçada kart satıra inmeli (çizilmedi) |
| **B Gece** | Tek gece sahnesi: arabanın önünden arkasına karga, rakun, bukalemun, baykuş; karıncalar altta | ışık: çalışan lambanın altında, biten loşta, bekleyenin yalnız gözleri görünür | Açık temada da gece kalır. 1440'ta ~1100 px yükseklik ister. Çok parçada sahne büyümez. Bekleyen rol yalnız gözünden tanınmaz, yazıya muhtaç |
| **C Damla** | Arabanın altından damlalar iner: uzunluk süre, uçtaki leke tutar | damlanın ucu: asılı damla çalışıyor, kurumuş leke bitti, sıçramış leke takıldı, kesik iz bekliyor | Leke rengi rol rengi oldu; "küçük leke" kuralını ve üç renk sınırını zorlar. Yeşil leke ile yeşil "bitti" karışabilir. Süre ölçeği görevden göreve değişir |

**Karar (ürün sahibi, 2026-12-27): A.** Bekleyen parça kontur yerine B'deki gibi gösterilir: kart karanlık, yalnız
karakterin gözleri görünür (iki temada da). Taslakta A hâlâ konturludur, uygulama bu karara uyar. B ve C uygulanmaz.

## DESIGN.md'den ayrılan yerler

| Kural | Burada | Neden |
|---|---|---|
| §1 Logo: "araba silueti kaçınılacak" | Logoda geçerli. Araba yalnız rol çizimlerinde | Ürün sahibi kadroyu arabayla onayladı |
| §1 "Süs yok" | Rol başına bir çizim var | Çizim rolü ve durumu taşır, süs değil |
| §1 "Tek daire bekleme simgesi", dik köşe | Arayüzde aynen. Eğri yalnız çizimde ve C'nin damlalarında | — |
| §1 "Aynı anda en çok üç renk" | A'da nötr + mavi + bir durum rengi. Araba kırmızısı çizime aittir | C bunu aşar (yukarıda) |
| §8 Ayarlar: model seçici + danışman tablosu | "Model" sekmesi "Kadro" oldu, tablo karta döndü | — |
| §5 Sohbet · İnceleme | Araya "İş başında" sekmesi girdi | Ayarlar'daki "Kadro" ile karışmasın diye ayrı ad |
| `desktop-ui/AGENTS.md`: "kart yığını yok" | Beş rol kartı var | Çerçevesiz, dik köşe, zemin tonuyla ayrılır |

Sözlüğe girenler (`cli/copy.py`): Kadro, Lider, İşçi, Araştırmacı, Tasarımcı, Denetçi, parça, İş başında, Devir,
"Kadroyu kabul et", "Böyle başla", "Bölmeden yap", "Bu oturumda bir daha sorma", "Bu görev bölünmedi", "kota okunamıyor",
"Plan kaldırmaz", "yazdıkların eğitimde kullanılır", "Yeniden dene", "Lidere ver".

## Arka uçtan gereken veri

**YENİ** = çekirdekte bugün yok ya da arayüze açılmıyor.

| Parça | Veri |
|---|---|
| Rol kartı: model, sağlayıcı, düşünme | `core/advisor.advise()` → rol başına `RoleAdvice.target`. Beş rollü kadro **YENİ**: bugün `model_roles` yalnız compact, refine, subagent biliyor |
| Karttaki tek cümle neden | **YENİ**: kadroyu öneren modelden gelir, kısa tek cümle. Sayı içermez |
| "ayda ~N iş" | `Candidate.month_pct` (`llm/plans.month_share_pct`): N ≈ 100 ÷ pay. Tahmindir; kaynak etiketi (`[tahmin]`) bu ekranlarda çizilmedi |
| "kota okunamıyor" | Sağlayıcının `LimitWindow`'u yoksa ya da kapı uygulanamadıysa (ChatGPT) |
| "Kadroyu kabul et" | `/model advise apply` |
| Değiştir: aday listesi, "uygun değil" nedeni | `advisor.candidate_rows()` → `Candidate`. Neden: `capacity.judge()` kararı ("Plan kaldırmaz") + rol kuralı **YENİ** (görsel girdi, lider gücü, işçiyle aynı model) |
| Ne alır: görsel, video, ses | models.dev `modalities.input`. Bugün yalnız `images` okunuyor (`llm/opencode.py`); video ve ses **YENİ** |
| "yazdıkların eğitimde kullanılır" | `Candidate.training` (`PlanFacts.training`) |
| Düşünme seçenekleri | `Candidate.efforts` |
| Bölüşüm planı ve onay | **YENİ**: olay (parça no, rol, iş, sıra bağı, gerekçe) ve `PermissionRequested` benzeri bekleme. "Bu oturumda bir daha sorma" oturum ayarı |
| "Bu görev bölünmedi" gerekçesi | **YENİ**: liderin bölmeme kararı tek cümleyle |
| Parça durumu, süre, tutar | Bitince `SubagentResult` (`subtype`, `duration_ms`, `total_cost_usd`). Canlı ilerleme **YENİ** (DESIGN.md §9 "alt ajan canlı ilerleme") |
| Tek satır sonuç | Çalışırken son `ToolStarted.summary`, bitince `SubagentResult.result`'ın ilk cümlesi **YENİ** |
| Takıldı | **YENİ**: döngü korumasının ya da adım sınırının parça düzeyinde olayı; "Yeniden dene", "Lidere ver" |
| Çağrılmayan rol ve nedeni | **YENİ**: bölüşüm planında |
| Devir | **YENİ**: sağlayıcı sınır yanıtını yakalama, başka sağlayıcıdan aday (aynı aday listesi), plan ve biten parçaları aktarma, "yalnız bu görev / kadroda da" |
| Küçük baş | Arayüz varlığı; veri gerekmez, yalnız rol adı |

Arayüz hesap yapmaz: "ayda ~N iş", uygunluk ve neden çekirdekte saf işlevdir.

## Üretime geçerken

- Çizimler 2–3 MB PNG. Kart için ~900 px genişlikte sıkıştırılmış kopya, küçük boy için hazır kırpılmış 96 px kare dosya gerekir.
- Kontur süzgeci Chromium'da denendi (Electron hedefi). Başka motorda bakılmadı.
- Baş ve göz kırpımları elle ölçüldü; çizim değişirse `ROLES` satırı yeniden ölçülür.

## Ürün sahibinin vereceği kararlar

1. (Karar verildi: A, bekleyenler gözleriyle.)
2. Görevdeki sekmenin adı "İş başında" mı.
3. (Karar verildi: bölüşüm otomatik, onay ekranı uygulanmaz. İşçi sormadan yazar.)
4. Devirde varsayılan: "yalnız bu görev" mi, "kadroda da değişsin" mi.
5. Takılan parçada varsayılan eylem: yeniden denemek mi, lidere vermek mi.
6. Tek model bağlıyken Denetçi kartı ne göstersin (çizilmedi).
7. Arka plan işleri (bağlam özeti, istek netleştirme) Kadro'da tek satır olarak görünsün mü (çizilmedi).
