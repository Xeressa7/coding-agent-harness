# openhood masaüstü — yeni yön (Berna)

## Karar ve durum

Masaüstü arayüzü web teknolojisiyle yazılır, **Electron** ile çalışır. Python çekirdeği arka planda süreç
olarak çalışır, arayüz onun olay akışını dinler ve komut gönderir. Bu alanda masaüstü uygulamalarının hepsi
bu yoldan gidiyor: Claude, ChatGPT, Codex, Cursor, Hermes. OpenCode da Tauri'den Electron'a geçti.

**İskelet hazır:** 15 Aralık akşamı `desktop-ui/` altında Electron + React + sidecar'ı kurdun ve PySide6'yı
kaldırdın. Doğru yön. Ama görünüm hâlâ eski Qt ekranlarının aynısı (karşılama, beş sayı kartı, öneri düğmeleri).
Artık işin teknolojiyi taşımak değil, aşağıdaki **tasarımı uygulamak.**

Harness'ın rengi pembeden **kehribara** geçiyor. Renk `themes.py`'den geliyor, bu değişikliği biz yapıyoruz.
Arayüzde renk sabiti yazma, hep `themes.py`'nin CSS değişkenlerini kullan.

## Hedef: bu tasarım

Klasör: `docs/tasarim/masaustu/` (depoda).

- `index.html` tarayıcıda açılan, tıklanabilir taslak. Önce bunu baştan sona gez.
- `DESIGN.md` uygulayacağın rehber. Marka (yazı tipleri, renk rolleri, biçim dili), simge takımı, Türkçe
  üslup kuralları, her panelin çekirdekteki hangi olaydan beslendiği ve çekirdekte henüz olmayan (YENİ) işler.

Tasarımı birebir uygula. Değiştirmek istediğin bir yer olursa önce gerekçesiyle sor.

## Sıra (her adım ayrı dal, ayrı pull request)

1. **Marka temeli:** `DESIGN.md` bölüm 1-3. Yazı tipleri (Martian Mono + Instrument Sans, gömülü), simge
   takımı (taslaktaki `<symbol>`'ler, hazır ikon kütüphanesi değil), biçim dili (dik köşe, kılcal çizgi, kutu
   yerine zemin tonu), Türkçe üslup. Bütün ekranlar bunun üstüne kurulacak.
2. **Çalışma alanı, Sade kip:** sohbet (markdown işlenmiş, araç satırları) ve sağdaki "Harness neye karıştı" rayı.
   Bu ekran jüriye gösterilecek ekran, en çok emeği buna ver.
3. **Kaput açık kipi:** adım şeridi, bağlam penceresi, model rolleri, maliyet ve kota, geri alma noktaları.
4. **İnceleme:** dosya bazlı diff, "Kalsın / Geri al".
5. **Ayarlar:** model ve danışman önerisi, izinler, bağlantı kartları, temalar.
6. **Görevler** (klasöre dayalı), **Katmanlar**, **Çıktılar**.

## Çalışma kuralları

- `main` artık korumalı: doğrudan push kabul edilmiyor. **Kendi dalında çalış, pull request aç,** ürün sahibi onaylayınca birleşir.
- Çekirdeğe (`core/`) dokunman gerekirse bunu ayrı bir PR'da yap ve açıklamada nedenini yaz.
  `DESIGN.md`'deki YENİ işaretli çekirdek işlerini önce ürün sahibiyle konuş.
- Kullanıcıya görünen metin Türkçe ve doğru harflerle (ş, ı, ğ, ü, ö, ç). `DESIGN.md`'deki üslup kurallarına uy:
  "commit et" yerine "Depoya işle" gibi.
- Her PR'a ekran görüntüsü ekle.

## Başlamadan

`DESIGN.md`'yi ve taslağı inceledikten sonra **ne anladığını 5-6 cümleyle yaz** ve ürün sahibine gönder:
ilk PR'da ne olacak, mevcut `desktop-ui/` ekranlarından hangileri yeniden yazılacak, çekirdekten neye ihtiyacın var.
