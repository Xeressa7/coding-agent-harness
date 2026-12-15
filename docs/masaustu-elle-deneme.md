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

## 5b. Kaput, Çizelge, üst çubuk, palet, yan yana, Katman denemesi

- [ ] **Kaput** sekmesi: modelin her adımda aldığı parçalar (talimat bölümleri, araç listesi) token sayılarıyla listeleniyor. Bir katmanı kapatınca "sabit yük" hemen düşüyor. Görev sürerken katman anahtarları kilitli.
- [ ] **Bağlam halkası ve adım çizgisi** (Kaput): halkanın ortasında yüzde ve yanında tek cümle var. "Adım adım maliyet" çizgisi her model çağrısının maliyetini çizer, en pahalı adım işaretli ve sayılar yazılı. Fiyat bilinmiyorsa token sayısına göre çizer ve bunu söyler. İkisi de yoksa hiçbir adımı işaretlemez, sakin bir boş metin çıkar. Tek adımda ya da eşitlikte işaret yok.
- [ ] **Akış** (Bağlam paneli): her adım düşey çizgide bir düğüm, düz Türkçe fiil, tek satır ayrıntı ve sağda süre. Yalnız çalışan adım yavaşça atar. Kontrol noktası, talimat ve katman müdahaleleri ayrı uyarı renkli satırlar. Olayda olmayan ayrıntı (ör. "test geçti") yazmıyor.
- [ ] **Sağlayıcı kartları** (Ayarlar > Bağlantılar ve ana sayfadaki "Sağlayıcı bağla"): "Hesapla giriş", "API anahtarı", "Yerel" grupları. Her kartta ad, tek satır açıklama, durum ve tek düğme (Bağlan, Yönet, Kontrol et). Bağlı kartlar daha soluk. Logo yerine baş harf dairesi var (logo eklemek için `desktop-ui/src/logos/README.md`).
- [ ] **Üst çubuk**: bağlam yüzdesi, token ve maliyet görünüyor. Kota satırları yalnız sağlayıcı verirse çıkıyor, veri yoksa çubuk boş kalmıyor, hiç görünmüyor.
- [ ] **Çizelge** sekmesi: her görev bir satır, dosyalara tıklayınca diff açılıyor. "Klasör bu noktaya dönsün" sorudan sonra dosyaları görev öncesine getiriyor ve o görev ile sonrakileri çizelgeden siliyor.
- [ ] **Çizelge kalıcılığı**: görev yap, uygulamayı kapatıp aç, oturumu kenar çubuğundan aç. Çizelge aynı görevlerle geri gelmeli ve "Bu görevden önceki hâle dön" çalışmalı. Noktalar `~/.openhood/checkpoints/<klasör>/points/<oturum>.json` dosyasında. Dosyayı silip ya da bozup açınca uygulama çökmemeli, çizelge boş kalmalı ve tek cümlelik bir açıklama çıkmalı.
- [ ] **Ctrl+K** komut paleti: eylemler, oturumun sekmeleri, sayfalar ve oturum arama. Ok tuşları, Enter, Esc.
- [ ] **Yan yana göster** (geniş pencerede): sohbet bir yanda, dosyalar ya da çizelge öbür yanda. Dar pencerede düğme gizli.
- [ ] **Bildirim**: Ayarlar > Görünüm'den açılır. Pencere odakta değilken görev "Bitti" ya da "İzin bekliyor" olunca sistem bildirimi gelir.
- [ ] **Hafıza satırı**: Bağlam panelindeki "Hafıza" bölümü, görevde hafıza katmanının ne yaptığını (not haritası, anılan notlar) listeler. Hafıza katmanı kapalıysa "kullanılmadı" yazar.
- [ ] **Katman denemesi** sekmesi: görev yaz, B kolunda kapatılacak katmanları seç, **Karşılaştır**. Uyarı penceresi iki kat kota harcadığını ve izin sormadan çalıştığını söylüyor. İki kol projenin ayrı kopyasında koşuyor, asıl proje değişmiyor. "Kapat ve kopyaları sil" geçici klasörleri siliyor.
- [ ] **Katman denemesi sonucu**: A ve B yan yana, her kolda adım, araç, token, maliyet, süre, değişen dosyalar, kontrol sonucu, son cevap ve dosya farkı. Kazanan ölçü hafifçe vurgulu. "Tek koşu kanıt sayılmaz" notu ekranda. Küçük bir işaret iki kolun talimat ve araç şemasının aynı olup olmadığını söylüyor. Koşu sürerken ekran **Durdur**'a kadar canlı güncelleniyor (itme iletisi, yoklama yok).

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
- Çizelge görev görev ilerler, adım adım değil: anlık görüntü her görevden önce alınır. Önceki oturumun noktaları kontrol deposundaki görüntülere bağlıdır: depo temizlenmişse o kayıtlar atlanır.
- Sağlayıcı kartlarında marka logosu yok (baş harf dairesi). Logo dosyası eklenirse `desktop-ui/src/logos/<sağlayıcı>.svg` olarak, tek renk ve `currentColor` ile.
- Müdahale notları (kontrol noktası, talimat) hem sohbette hem Akış'ta görünür.
- Adım maliyet çizgisi son 120 model çağrısını gösterir. Sağlayıcı kullanım sayısı vermezse çizgi boş kalır.
- Katman denemesi tek koşudur, istatistik vermez. Çok tekrarlı ölçüm için `harness eval` var. Kontrol komutu kopyada çalışır ve bilgisayarın başka yerlerine de erişebilir.
- Üst çubuktaki bağlam penceresi ve kota, gerçek sağlayıcı verisiyle denenmedi (sahte modelde sayı yok).
- Paket: kod imzası yok, yalnız Windows 11 x64'te denendi.

## Bulgu kaydı

| Madde | Ne gördüm | Ne bekliyordum | Önem |
|---|---|---|---|
| | | | |
