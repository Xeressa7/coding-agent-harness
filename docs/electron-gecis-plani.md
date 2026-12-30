# Masaüstü: PySide6'dan Electron'a geçiş planı

Durum: **Geçiş bitti (Aşama 0-6, 2026-12-15).** Güncel tasarım `docs/tasarim/masaustu/` altındadır.
Bu belge geçişin planı ve sonuçlarıdır. İlk tasarım taslağı: oturum odaklı sol ray, oturumun
içinde Sohbet / Değişiklikler / Terminal / Dosyalar sekmeleri, üstte model ve maliyet çubuğu.

## Neden

PySide6 ile istenen görsel kalite (Claude Code, Kiro, Copilot düzeyi) zor ve pahalı. Bu araçların
hepsi web teknolojisiyle yapılmış: CSS, animasyon, hazır bileşenler. Çekirdek (ajan, araçlar,
ortamlar, hafıza) Python'da kalır, yalnız ekran katmanı değişir.

## Elimizdeki zemin (yeniden yazılmayacak olanlar)

- `cli/desktop` içinde **1.826 satır Qt'den bağımsız mantık** var: `viewmodel`, `tab`, `review`,
  `tasks`, `files`, `memory`, `projects`, `settings`, `customizations`, `sidebar`, `usershell`,
  `terminal`, `overview`, `runner`. Bunlar arka uç olarak aynen kalır.
- **3.395 satır Qt kodu** (`*_page.py`, `widgets`, `qss`, `window`) web arayüzüyle değişir.
- `cli/web.py` zaten FastAPI + WebSocket ile olayları JSON olarak akıtıyor (`TypeAdapter[Event]`).
  `fastapi` ve `uvicorn` bağımlılıklarda var. Bu makinede Node 24 kurulu.
- Eksik olan parça `window.py`'nin görevi: sekmeleri, projeleri ve yeniden çizimi yöneten
  orkestrasyon. Bu, Qt'siz bir **`DesktopService`** olarak Python'da yazılacak.

## Mimari

```
Electron (ana süreç) --başlatır--> Python sidecar (FastAPI, 127.0.0.1, rastgele port + oturum belirteci)
Electron (arayüz: React + TypeScript + Vite) <--REST + tek WebSocket--> sidecar
sidecar = DesktopService + mevcut Qt'siz modüller + core/llm/tools/environments
```

- **REST:** komutlar ve okumalar (oturum aç/kapat, incele kabul/red, dosya ağacı, hafıza, ayarlar).
- **Tek WebSocket:** tüm oturumların olayları `session_id` ile işaretli akar. Cevaplar (izin ver,
  soruya yanıt, yönlendirme) REST ile gider.
- **Metinler:** Türkçe metin tek yerde, `cli/copy.py`'de kalır. Sabitler JSON olarak sunulur,
  parametreli olanlar hazır metinle arka uçtan gelir. Renkler `themes.py`'den CSS değişkenine
  çevrilir (web için `web_css()` zaten var), simgeler `glyphs.py`'den.
- **Güvenlik:** yalnız loopback, her açılışta yeni belirteç, `contextIsolation` açık,
  `nodeIntegration` kapalı, sıkı CSP. API anahtarları ve gizli ayarlar arayüze hiç gitmez.
  Her istek oturum kimliğiyle sınırlı, bir oturum diğerinin bağlamına dokunamaz.

## Aşamalar

Her aşama kendi başına bitirilir ve denenir. **PySide6 uygulaması eşitliğe kadar çalışır durumda kalır.**

| Aşama | İçerik | Boyut |
|---|---|---|
| 0. İz sürme (spike) | Electron kabuğu sidecar'ı başlatır, tek oturumun sohbeti ve izin kartı çalışır, paketlenip `.exe` olarak açılır. **En büyük risk (paketleme ve süreç yaşam döngüsü) burada erken çözülür.** Çıkış: devam / dur kararı. | S |
| 1. Arka uç | `DesktopService` + API. Mevcut 64 masaüstü testinin mantık kısmı API testine taşınır. | L |
| 2. Kabuk | Sol ray, üst çubuk, sekmeler, bağlam paneli (taslaktaki düzen), tema. | M |
| 3. Görünümler | Sohbet (izin, soru, yönlendirme, görsel yapıştırma), Değişiklikler, Terminal (arka plan komutu dahil), Dosyalar, sonra Projeler (+ Görevler), Hafıza, Özelleştirme, Ayarlar (+ sağlayıcı girişi). | L |
| 4. Güvence | Playwright ile Electron duman testleri, `copy` ve tasarım korumalarının TypeScript'e genişletilmesi, elle deneme listesi. | M |
| 5. Geçiş | PySide6 kodu, `desktop` isteğe bağlı bağımlılığı ve eski spec silinir. PyInstaller yalnız sidecar'ı paketler (Qt gidince küçülür), `electron-builder` hepsini kurulum paketine koyar. | M |

## Riskler

1. **İki dil.** Kodu ajan yazıyor ama iki tarafı tutarlı tutmak daha zor. API şemasını tek yerden
   (pydantic modelleri) üretip TypeScript tiplerini ondan türeterek azaltırız.
2. **Korumalar sessizce susabilir.** `test_copy_guard` ve `test_design_sources` yalnız Python'ı
   tarıyor. Aşama 4'te TypeScript'e genişletilmezse arayüzde sabit Türkçe metin ve renk kaçar.
3. **Sahipsiz süreç.** Electron kapanınca sidecar ve onun çocuk süreçleri (arka plan komutları)
   ölmeli. Hafızadaki "sahipsiz arka plan süreci" notu bunun gerçek bir Windows sorunu olduğunu söylüyor.
   Aşama 0'da Windows iş nesnesiyle sınanır.
4. **Sağlayıcı girişi.** OAuth akışlarının (ChatGPT, vb.) Electron'da nasıl açılacağı Aşama 0'da netleşmeli.
5. **Boyut.** Kurulum paketi yaklaşık 150-200 MB olur. Otomatik güncelleme kapsam dışı.
6. **Karar çakışması.** `dil-python` kararı çekirdek için geçerli kalır, ekran katmanı için TypeScript
   eklenir. Karar notu (`.memory/decisions`) onaydan sonra yazılmalı.

## Sizden gereken kararlar

1. Aşama 0'a (iz sürme) başlayalım mı? Sonucuna göre devam ya da vazgeçme kararını birlikte veririz.
2. Arayüz çatısı: **React + TypeScript + Vite** (önerilen), ağır bileşen kitaplığı olmadan.
3. PySide6 uygulaması eşitliğe kadar yanında kalsın mı? (önerilen: evet)

## Aşama 0 sonucu (bitti)

Klasör: `desktop-ui/` (Electron + React + TypeScript + Vite). Sidecar (spike dönemi): `openhood serve`
(`--token`, `--watch-parent`, `/health`, `/theme.css` eklendi), paket: `packaging/Sidecar.spec`.

Kanıtlananlar (hepsi gerçek Electron penceresiyle, `desktop-ui/smoke/` betikleri):

- Kabuk sidecar'ı rastgele portta başlatıp `/health`'e kadar bekliyor, pencere açılıyor, sohbet akıyor.
- İzin kartı gerçekten çalışıyor: ajan dosya yazmak ister, kart çıkar, Reddet'le dosya yazılmaz.
- Renkler `themes.py`'den geliyor (`/theme.css`), pencerenin stil dosyasında renk kodu yok.
- Belirteçsiz her istek ve WebSocket reddediliyor (403 / 1008).
- Pencere kapanınca sidecar kalmıyor. Electron zorla öldürülünce de sidecar kendiliğinden duruyor
  (stdin kapanınca durma, `--watch-parent`), sahipsiz süreç kalmıyor (risk 3 çözüldü).
- Paketlenmiş program (`electron-builder --dir`, sidecar `resources/sidecar` içinde) aynı sınamaları geçiyor.

Ölçüler: sidecar klasörü 54 MB, açılmış uygulama 387 MB (kurulum paketi sıkıştırılınca küçülür).

Açık kalanlar: Türkçe metinler geçici olarak `src/strings.ts`'de (risk 2, Aşama 4'te koruma genişletilecek),
paketlenmiş program klasörü ev dizinini proje sayıyor (proje seçimi Aşama 1), oturum başına ajan yok
(tek bağlantı = tek ajan, `DesktopService` Aşama 1), sağlayıcı girişi (OAuth) henüz denenmedi (risk 4).

Çalıştırma: `cd desktop-ui && npm install && npm run build && npx electron . --dev-sidecar --demo`.
Duman testleri: `node smoke/smoke.mjs`, `node smoke/orphan.mjs`, `node smoke/permission.mjs`
(paketlenmiş program için `PACKAGED=release/win-unpacked/Openhood.exe`).

## Aşama 1-4 sonucu (bitti, 2026-12-15)

**Arka uç (Aşama 1).** `cli/desktop/service.py` içinde Qt'siz `DesktopService`: oturumlar, görev ve
izin akışı, inceleme (kabul/ret), terminal, dosyalar, projeler, görevler, hafıza, özelleştirme,
ayarlar. `cli/desktop/api.py` bunu FastAPI olarak açar (REST + itme WebSocket'i `/api/events`),
başlatan komut gizli `openhood sidecar`. Her istek ve soket `?token=` ister. Türkçe metinlerin
tamamı `copy.py`'den `/api/texts` ile gider, tema `themes.desktop_css()` ile `/theme.css`'ten.
`tests/test_desktop_service.py`: 15 test (belirteç, oturum yalıtımı, izin akışı, inceleme, terminal,
dosya sınırı, ayarlarda anahtar çıkmaması, tema itmesi, kenar çubuğu, projeler).

**Kabuk ve görünümler (Aşama 2-3).** `desktop-ui/src/`: oturum merkezli sol ray (proje seçici, yeni
oturum, arama, durum grupları, sabitleme, altta Görevler/Hafıza/Özelleştirme/Ayarlar), oturumun içinde
Çalışma / Değişiklikler / Terminal / Dosyalar sekmeleri, sağda bağlam paneli, üstte model ve durum.
Ana sayfa, Projeler, Görevler, Hafıza, Özelleştirme, Ayarlar (görünüm değişince pencere anında
yenilenir). Bileşen kitaplığı yok, renk kodu yok.

**Güvence (Aşama 4).** `tests/test_desktop_ui_guard.py`: `desktop-ui/src` içinde Türkçe harf, renk
kodu ya da sidecar'ın göndermediği bir metin adı yazılırsa kırılır. Duman testleri yeni arayüze
taşındı (`smoke.mjs`, `permission.mjs` ret + izin, `orphan.mjs`), hem kaynaktan hem paketli
programla geçiyor.

**Dürüst notlar.**
- Sağlayıcı girişi pencerede var (Ayarlar > Bağlantılar): ChatGPT tarayıcı girişi, API anahtarı
  girme ve silme, yerel sunucu kontrolü. Anahtar pencereye hiç geri dönmez. Gerçek ChatGPT OAuth
  akışı otomatik testte sahte girişle denendi, gerçeği elle denenmeli (risk 4).
- Görsel yapıştırma henüz yok.
- Bulunan hata: sidecar'ın stdin izleyicisi Windows'ta aynı borunun tutamacını çocuk `git`
  süreçleriyle paylaşınca ilk görev sonsuza dek askıda kalıyordu. İzleyici artık kendi kopyasını
  okuyor, sürecin stdin'i NUL.
- Paketli program ev klasörünü değil `%APPDATA%\openhood-desktop\workspace` klasörünü açar (ev
  klasörü git deposuysa kontrol noktası hiç bitmezdi). Gerçek proje için Projeler > Proje ekle.

**Aşama 5 (PySide6'yı silme) yapıldı.** Silinenler: `cli/desktop/` içindeki Qt dosyaları
(`window`, `pages`, `widgets`, `qss` ve altı sayfa), `cli/native.py`, `openhood desktop` komutu,
`desktop` extra'sı (PySide6, qasync), `packaging/Openhood.spec`, `packaging/desktop_entry.py`,
`tests/test_desktop.py`, `tests/test_native.py`. Kalanlar: `service.py`, `api.py` ve Qt'siz
yardımcılar (`tab`, `viewmodel`, `runner`, `review`, `tasks`, `projects`, `sidebar`, `files`, `memory`...).
Qt'siz mantık testleri `tests/test_desktop_core.py`'ye taşındı (40 test), pencere testleri gitti
ve yerini `test_desktop_service.py` ile Electron duman testleri aldı. Git geçmişi eski kodu tutar.

**Aşama 6: ürünü görünür kılan eklemeler (2026-12-15).** Hepsi aynı sidecar üstünde, yeni bağımlılık yok.
- **Kaput** (modele giden her şey): talimat bölümleri, araçlar, katmanlar, düz SVG bağlam halkası ve adım
  adım maliyet çizgisi. Çizgi `ModelReplied.usage/cost_usd` değerlerinden gelir: önce maliyet, yoksa token,
  ikisi de yoksa işaret yok. En pahalı adım yalnız tek bir net zirve varsa işaretlenir.
- **Akış**: `ToolStarted/ToolFinished/HarnessIntervened` olaylarından kurulan düğüm zaman çizelgesi
  (`viewmodel.FlowItem`, anlık görüntüde `flow`). Olayın taşımadığı ayrıntı gösterilmez.
- **Sağlayıcı kartları**: dokuz sağlayıcı koddan okunur (`copy.DESKTOP_CONN_*`), üç grup, tek düğme.
- **Çizelge kalıcılığı**: noktalar (görev özeti, görüntü kimliği, zaman) gölge deponun içinde
  `points/<oturum>.json` dosyasına yazılır, oturum açılınca geri yüklenir (`Checkpoints.load`).
  SQLite yok. Dosya yoksa, bozuksa ya da bir kayıt depoda yoksa uygulama çökmez: o kayıt atlanır ve
  çizelge tek cümleyle nedenini söyler (`restore_problem`).
- **Katman denemesi arayüzü**: iki kol yan yana, kazanan ölçü vurgusu, kurulum farkı işareti, canlı
  `compare` itmesi, uyarı penceresi, durdur ve kopyaları sil.
- **Doğrulanmayanlar**: gerçek sağlayıcı kotası, bildirimlerin sistemde çıkması, gerçek ChatGPT girişi ve
  kurulum dosyasının uçtan uca denemesi elle denenmeli (`docs/masaustu-elle-deneme.md`).
