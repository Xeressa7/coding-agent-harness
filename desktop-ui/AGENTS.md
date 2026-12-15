# desktop-ui — masaüstü arayüzü (Electron + React)

## Hedef tasarım bağlayıcıdır

Bu klasördeki her arayüz işi `docs/tasarim/masaustu/` altındaki onaylı tasarımı uygular
(ürün sahibi onayı, 2026-12-15):

- `docs/tasarim/masaustu/DESIGN.md` — marka (yazı tipleri, renk rolleri, biçim dili), simge takımı,
  Türkçe üslup, ekranlar, her panelin çekirdekteki veri kaynağı, çekirdekte olmayan (YENİ) işler.
  Bir ekrana dokunmadan önce ilgili bölümünü oku.
- `docs/tasarim/masaustu/index.html` — tıklanabilir taslak (tarayıcıda aç). Ekran görüntüleri `ekranlar/`.

Tasarımdan sapacaksan önce kullanıcıya gerekçesiyle sor. Taslakta olmayan bir ekran ya da öğe ekleme.

## Kurallar

- Görünüm: iki kip (Sade varsayılan, Kaput açık). Ekran başına tek odak. Kutu ve kenarlık yerine boşluk,
  kılcal çizgi ve zemin tonu. Yuvarlak köşeli kart yığını, hazır ikon kütüphanesi (Lucide, Feather, Material)
  ve istatistik kartı panosu yok.
- Renk yalnız `src/openhood/cli/themes.py`'den gelir (`desktop_css` ile CSS değişkenleri). Arayüze renk sabiti
  yazma. Harness'ın rengi kehribardır, pembe kullanılmaz.
- Yazı tipleri: Martian Mono + Instrument Sans, pakete gömülü (OFL lisans dosyalarıyla).
- Kullanıcıya görünen metin Türkçe ve doğru harflerle (ş ı ğ ü ö ç İ), "sen" diliyle, noktalı virgülsüz.
  Yarı İngilizce iş dili yok ("commit et" değil "Depoya işle"). Üslup tablosu `DESIGN.md`'de.
- Çekirdeğe (`src/openhood/core/`) dokunma gerekiyorsa ayrı PR aç ve nedenini yaz. Mimari kural:
  `cli → core`, tersi yok.
- `main` korumalıdır: kendi dalında çalış, pull request aç, her PR'a ekran görüntüsü ekle.
