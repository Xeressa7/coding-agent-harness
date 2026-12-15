# Masaüstü uygulaması (Electron): elle deneme listesi

Otomatik testler sahte modelle koşar (`tests/test_desktop_service.py`, `tests/test_desktop_core.py`,
`desktop-ui/smoke/*.mjs`). Bu liste, onların **göremediği** şeyleri denemek için: gerçek model,
gerçek fare ve klavye, paketli program. Görmediğin bir şey bulgudur: en alttaki tabloya yaz.

## Hazırlık

1. Temiz bir deneme klasörü aç (gerçek projeni bozmamak için):
   ```powershell
   mkdir C:\deneme\masaustu; cd C:\deneme\masaustu; git init
   "def selam(ad):`n    print('merhaba')`n    return ad`n" | Out-File -Encoding utf8 app.py
   git add -A; git commit -m ilk
   ```
2. Gerçek bir modele bağlan: pencereyi aç, **Ayarlar > Bağlantılar** üzerinden ChatGPT girişini yap ya da bir API anahtarı gir (terminal gerekmez).
3. Başlat:
   ```powershell
   cd C:\Users\bernasuljevic\Desktop\coding-agent-harness\desktop-ui
   npm install
   npm run build
   npx electron . --dev-sidecar --project C:\deneme\masaustu
   ```
   Sahte modelle hızlı deneme için `--demo` ekle (anahtar gerekmez).
   Kurulumlu: `uv run pyinstaller packaging/Sidecar.spec --noconfirm`, sonra `npm run dist`,
   sonra `desktop-ui\release\Openhood-Kurulum-0.1.0.exe`'yi çift tıkla. Başlat menüsüne ve masaüstüne
   Openhood kısayolu gelir, terminal gerekmez.

## 1. Açılış ve görünüm

- [ ] Pencere açılıyor, solda ray (proje, Yeni oturum, arama, altta Görevler/Hafıza/Özelleştirme/Ayarlar), ortada ana sayfa.
- [ ] Ana sayfada sayaçlar (proje, açık oturum, çalışan/biten/sorunlu görev) gerçek sayıları gösteriyor.
- [ ] Ray daralıp genişliyor. Pencereyi küçültünce düzen bozulmuyor, yazılar kesilmiyor.
- [ ] Ayarlar > Görünüm: başka bir tema seç, pencere hemen o temaya geçiyor, yeniden açınca hatırlıyor. Açık ve Kağıt temalarında yazılar okunuyor.

## 2. İlk görev ve izin kartı (en önemli güvenlik denetimi)

- [ ] Ana sayfadan "app.py'ye docstring ekle" gibi bir görev yaz, Enter: oturum açılıyor, solda "Çalışıyor" grubuna giriyor, aşamalar ve bağlam paneli doluyor.
- [ ] Dosya yazdıran adımda izin kartı çıkıyor ve **diff'i gösteriyor**. Görev kart cevaplanana kadar ilerlemiyor.
- [ ] **Reddet**: dosya değişmiyor. **İzin ver**: yalnız o dosya değişiyor. **Oturum boyu**: aynı araç bir daha sormuyor.
- [ ] Ajan soru sorarsa soru kartı çıkıyor, cevap yazınca görev sürüyor.
- [ ] **Durdur**: görev duruyor, oturumda "Yarım kaldı" notu var.

## 3. Çoklu oturum

- [ ] **Yeni oturum** ile ikinci oturum aç, ikisi aynı anda çalışırken birinin izin beklemesi ötekini durdurmuyor.
- [ ] Her oturumun kendi sohbeti, dosyaları ve değişiklikleri var, birbirine karışmıyor.
- [ ] Sabitleme (iğne) ve arama çalışıyor. Oturumu kapatınca görev duruyor, diğerleri sürüyor.
- [ ] Eski bir oturum kenar çubuğundan açılınca geçmişiyle geliyor.

## 4. Değişiklikler, Terminal, Dosyalar

- [ ] Değişiklikler sekmesi görev bitince doluyor: dosya listesi, diff, **Kabul et / Reddet / Hepsini kabul et**. Reddet dosyayı eski haline getiriyor, görev sürerken reddetme kapalı.
- [ ] Terminal: komut yaz, Enter, çıktı sağda. "Arka planda" ile başlatılan komut sürüyor ve durdurulabiliyor. Çıktıda anahtar değeri görünmüyor. Görev sürerken komut satırı kilitli.
- [ ] Dosyalar: proje klasörü ve git geçmişi geziliyor, yalnız okunur, proje dışına çıkılmıyor.

## 5. Görevler, Hafıza, Özelleştirme, Projeler

- [ ] Görevler: açık oturumlar ve geçmiş, durum filtreleri ve arama çalışıyor.
- [ ] Hafıza: `.memory` notları listeleniyor, aranıyor, açılıyor (salt okunur).
- [ ] Özelleştirme: skill'ler, talimat dosyaları ve kancalar gerçek dosyalardan geliyor.
- [ ] Projeler: **Proje ekle** klasör seçtiriyor, başka projeye geçince oturumlar karışmıyor, açık oturumu olan proje listeden kaldırılamıyor.

## 6. Ayarlar (gerçek model)

- [ ] Model ve düşünme düzeyi listeleri doluyor, seçince bir sonraki görev o modelle çalışıyor. Görev sürerken kilitli.
- [ ] Katmanlar açılıp kapanıyor. İzinler bölümü doğru modu gösteriyor.
- [ ] Bağlantılar: bağlı olanlar işaretli, **anahtar değeri hiçbir yerde görünmüyor** (alan maskeli, kaydedince boşalıyor).
- [ ] Bağlantılar: API anahtarı gir, kaydet, **Bağlantıyı kes** ile sil. Yanlış bir anahtar girince kaydedilmiyor ve düz bir mesaj çıkıyor.
- [ ] Bağlantılar: **ChatGPT > Giriş yap** varsayılan tarayıcıda giriş sayfasını açıyor, giriş bitince satır kendiliğinden "bağlı" oluyor. Giriş yaparken **Bağlantıyı kes** kilitli.
- [ ] Ayarı değiştirip kapat-aç: terminal sohbetindeki `/status` ile aynı modeli gösteriyor.

## 7. Paketli program

- [ ] `Openhood.exe` çift tıklayınca açılıyor (Python/uv kurulu **olmayan** bir makinede de dene, en değerli deneme bu).
- [ ] İlk açılışta ev klasörü değil `%APPDATA%\openhood-desktop\workspace` açılıyor, **Proje ekle** ile gerçek proje seçilebiliyor.
- [ ] Yukarıdaki 2-6 maddelerini paketli programda en az bir kez geç.
- [ ] Windows SmartScreen uyarısı çıkabilir (imzasız, beklenir).

## 8. Kapanış ve temizlik

- [ ] Pencereyi kapat: Görev Yöneticisi'nde `openhood-sidecar` ya da `python` süreci kalmıyor (arka plan komutu başlattıysan da).
- [ ] Görev sürerken kapat: süreç yarım kalmıyor, yeniden açınca o görev "Yarım kaldı".
- [ ] `~/.openhood/sessions` altında oturum kayıtları var, terminal sohbetinde `/resume` ile açılıyor.
- [ ] Proje klasöründe beklenmeyen dosya yok (`git status`): yalnız ajanın izinle yazdıkları.

## Bilinen sınırlar (bulgu sayma, ama bilerek karar ver)

- Aynı klasörde iki oturum aynı dosyayı değiştirirse son yazan kazanır, yalnız uyarı var.
- İnceleme ve reddetme tüm klasörü görev öncesi anlık görüntüyle karşılaştırır, elle yapılan değişiklik de geri alınabilir.
- Eski oturum açılınca Terminal sekmesinde önceki komutlar yok, yalnız yenileri.
- MCP ve eklenti listesi yok, projede MCP desteği yok.
- Proje listesi yalnız açtığın klasörleri hatırlar, klasörleri taramaz.
- Sağlayıcı girişi pencerede var, ama gerçek ChatGPT OAuth akışı yalnız elle denendi (otomatik testte sahte giriş kullanıldı).
- Görsel yapıştırma yok. Hafıza ve Dosyalar salt okunur.
- Paket: kod imzası yok, yalnız Windows 11 x64'te denendi.

## Bulgu kaydı

| Madde | Ne gördüm | Ne bekliyordum | Önem |
|---|---|---|---|
| | | | |
