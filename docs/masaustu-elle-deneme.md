# Masaüstü uygulaması: elle deneme listesi

Otomatik testler sahte modelle ve ekransız (offscreen) Qt ile koşar. Bu liste, onların
**göremediği** şeyleri denemek için: gerçek model, gerçek fare ve klavye, gerçek pencere,
paketli exe. Her maddede ne yapacağın ve ne görmen gerektiği yazıyor. Görmediğin bir şey
bulgudur: maddenin yanına yaz.

## Hazırlık

1. Temiz bir deneme klasörü aç (gerçek projeni bozmamak için):
   ```powershell
   mkdir C:\deneme\masaustu; cd C:\deneme\masaustu; git init
   "def selam(ad):`n    print('merhaba')`n    return ad`n" | Out-File -Encoding utf8 app.py
   git add -A; git commit -m ilk
   ```
2. Gerçek bir modele bağlı ol (terminalde `openhood` açıp `/connect`, sonra çık).
3. İki biçimde dene, ikisinde de aynı listeyi geç:
   - **Kaynaktan:** deneme klasöründen `uv run --project C:\Users\bernasuljevic\Desktop\coding-agent-harness openhood desktop`
   - **Paketli:** `dist\Openhood.exe` (önce yeniden üret: `uv run pyinstaller packaging/Openhood.spec --noconfirm`, çünkü son sayfalar eski exe'de yok).

Sahte modelle hızlı duman testi: `Openhood.exe --demo`.

## 1. Açılış ve görünüm

- [ ] Pencere açılıyor, başlık "Openhood", renkler **mor** tema (kenar çubuğu koyu lacivert-mor, vurgu mor). Terminal sohbetinde başka tema kayıtlı olsa bile.
- [ ] Kenar çubuğunda yedi sayfa: Ana sayfa, Çalışma alanı, İnceleme, Görevler, Terminal, Hafıza, Ayarlar. Tıklayınca vurgulu olan sayfa gerçekten açılan sayfa (yanlış sayfa vurgulanmamalı).
- [ ] Pencereyi küçült/büyüt: sağ bağlam paneli dar pencerede gizleniyor, metin taşmıyor, yatay kaydırma çıkmıyor.
- [ ] Yüksek ölçek (Windows ekran ölçeği %150, %200): yazılar bulanık ya da kesik değil.
- [ ] Windows açık tema + koyu tema: uygulama kendi koyu temasında kalıyor.
- [ ] Görev çubuğu simgesi ve pencere simgesi doğru.

## 1b. Ana sayfa ve kenar çubuğu (Aşama A)

- [ ] Kenar çubuğu dört grupta: Çalışma, Geliştirme, Bilgi, Tercihler. `«` ile daralıyor (yalnız simgeler, üzerine gelince ad), `»` ile geri açılıyor.
- [ ] Ana sayfa: karşılama saate göre değişiyor, rozet gerçek durumu söylüyor (Hazır, N görev çalışıyor, N oturum senden bekliyor).
- [ ] Dört sayı gerçek: Açık oturum, Çalışan görev, Biten görev, Sorunlu görev. Bir görev bitirince Biten görev artıyor.
- [ ] Proje kartı: doğru dal adı ve değişen dosya sayısı. Git olmayan klasörde "Git bilgisi yok" yazıyor, sayı uydurmuyor.
- [ ] Öneri düğmeleri (Projeyi analiz et ...) kutuyu dolduruyor, kendiliğinden başlatmıyor.
- [ ] Model düğmesi Ayarlar'a götürüyor. Orada model değişince düğmedeki ad da değişiyor.
- [ ] Hiç görev yokken "Henüz görev yok" kartı ve "Görev yaz" düğmesi çıkıyor, kutuya odaklanıyor.
- [ ] Çalışma alanında sağ panel "Paneli gizle / göster" ile kapanıp açılıyor. Dar pencerede panel ve düğmesi gizli.
- [ ] Sağ panelde Durum (durum rozeti, model, şu anki görev) ve Git değişiklikleri kartları var.
- [ ] Kenar çubuğunda açık oturumlar durum simgesiyle (`●` çalışıyor, `?` senden bekliyor, `·` boşta) görünüyor. Uzun ad kesiliyor, üzerine gelince tamamı çıkıyor.

## 1c. Projeler (Aşama B)

- [ ] Kenar çubuğunda "Projeler" var. Sayfada açtığın klasörler kartlarla listeleniyor: ad, yol, git dalı, değişen dosya sayısı, açık oturum sayısı, son açılış.
- [ ] **Proje ekle**: klasör penceresinden gerçek bir klasör seç. Ana sayfa o projeye geçiyor ("... projesinde çalışıyorsun"), Proje sayısı artıyor.
- [ ] Yeni projede bir görev başlat: oturum o klasörde çalışıyor (ajanın yazdığı dosya o klasörde, öbüründe değil).
- [ ] İki projede iki görevi aynı anda çalıştır: "aynı klasörde başka oturum" uyarısı çıkmıyor (farklı klasörler). Aynı projede iki görevde çıkıyor.
- [ ] Kenar çubuğunda açık oturumlar proje adının altında gruplanıyor.
- [ ] Etkin olan projede "Aç" yok. Başka projede **Aç** ana sayfayı o projeye çeviriyor.
- [ ] **Listeden kaldır**: yalnız listeden çıkarıyor, klasör diskte duruyor. Etkin proje ya da açık oturumu olan proje kaldırılamıyor (düğme kapalı, nedeni tooltip'te).
- [ ] Klasörü silinmiş proje "Klasör bulunamadı" rozetiyle çıkıyor, açılamıyor, kaldırılabiliyor.
- [ ] Uygulamayı kapat-aç: proje listesi duruyor (`~/.openhood/projects.json`). Dosyayı bozunca uygulama yine açılıyor.
- [ ] `Openhood.exe --demo` projeleri kullanıcı dosyasına yazmıyor.
- [ ] Başka projede Hafıza sayfası o projenin `.memory` klasörünü gösteriyor.

## 1d. Görevler, İnceleme, Terminal, Hafıza, Ayarlar (Aşama C)

- [ ] **Görevler**: Geçmiş'in üstünde Tümü / Biten / Sorunlu / Durduruldu düğmeleri, her birinde sayı var. Birine basınca liste daralıyor, arama kutusu görev metninde arıyor. Hiç görev yokken "Henüz görev yok", filtre sonuç vermezken "Eşleşen görev yok".
- [ ] **İnceleme**: Başlığın yanında "N dosya · +x −y" toplamı, altında git dalı ve değişen dosya sayısı (klasör git deposu değilse satır yok).
- [ ] İncelenecek bir şey yokken kart çıkıyor: "Yenile" ve "İnceleme görevi ver". İkincisi Ana sayfadaki kutuya bir inceleme isteği yazıyor, kendisi başlatmıyor.
- [ ] Kabul et / Reddet sonrası altta "Son incelemeler" listesinde dosya, karar ve saat görünüyor. Yeni oturumda liste sıfırlanıyor.
- [ ] **Terminal**: İki oturum açıkken üstte her oturum için bir düğme var. Birine basınca o oturumun komutları ve arka plan işleri görünüyor. Tek oturumda düğme yok.
- [ ] **Hafıza**: Birden çok klasör varsa (Bilgiler, Kararlar, ...) Tümü ve klasör düğmeleri var, biri listeyi o klasöre daraltıyor. Arama onunla birlikte çalışıyor.
- [ ] **Ayarlar**: Model / Görünüm / İzinler / Katmanlar / Bağlantılar düğmeleri, her biri yalnız kendi kartını gösteriyor. Model ve katman değişikliği eskisi gibi çalışıyor, görev sürerken kilitli.

## 1e. Terminal'e komut yazma

- [ ] Terminal sayfasının altında komut satırı var. `echo merhaba` yazıp Enter'a basınca "Senin komutların" altında çıkıyor, çıktısı sağda.
- [ ] Çıkış kodu sıfır değilse (`exit 3`) komut ✗ ile işaretleniyor ve "çıkış kodu 3" yazıyor.
- [ ] Komut proje klasöründe çalışıyor (`pwd`, `ls`). Bir komuttaki `cd` sonrakini etkilemiyor.
- [ ] Ajan görev çalıştırırken satır kapalı ve nedeni yazıyor. Önceki komut sürerken de kapalı.
- [ ] Anahtar sızmıyor: `echo $OPENAI_API_KEY` gibi bir komut boş dönüyor.
- [ ] Yazdığın komutlar ajanın sohbetinde ve görev geçmişinde görünmüyor, ajan çıktıyı bilmiyor.
- [ ] Bir dosyayı değiştiren komuttan sonra İnceleme'de o dosya görünüyor (ajanın değişikliğiyle birlikte, ayırt edilmiyor).
- [ ] İki oturumda komut, seçili oturumun klasöründe çalışıyor. 120 saniyeyi aşan komut "zaman aşımı" ile kesiliyor.

## 1f. Kenar çubuğu, sayaç, Dosyalar, Özelleştirme, değişiklik paneli

- [ ] Kenar çubuğunda "Oturumlarda ara" kutusu var. Yazınca açık ve kayıtlı oturumlar daralıyor, sonuç yoksa "Eşleşen oturum yok".
- [ ] Açık oturumlar duruma göre gruplanıyor: Senden bekliyor, Çalışıyor, Boşta. Birden çok proje açıksa satırın sonunda proje adı var. Ajan dosya değiştirince satırda +N görünüyor.
- [ ] Bir oturuma sağ tıkla: Sabitle. Sabitlenenler en üstte. Uygulamayı kapat-aç, sabit duruyor (`~/.openhood/pins.json`). Aynı menüyle kaldırılıyor.
- [ ] Uzun oturum adı satırda kesiliyor, fareyi üstüne getirince tamamı tooltip'te.
- [ ] Çalışma alanının üstünde token ve maliyet etiketi var (görev bittikten sonra). Fiyatı bilinmeyen modelde yalnız token yazıyor.
- [ ] **Dosyalar**: proje klasörünün ağacı, klasör açılınca içi okunuyor. Dosyaya basınca sağda önizleme (ikili dosyada "metin değil"). .git, node_modules gibi klasörler listede yok.
- [ ] Dosyalar > Git geçmişi: son commit'ler, saat ya da tarihle. Git deposu değilse "git deposu değil".
- [ ] **Özelleştirme**: Skill'ler (kaynağıyla), Talimatlar (kullanıcı ve proje dosyası) ve Kancalar sayıyla listeleniyor. Bozuk bir skill varsa "N kayıt okunamadı" uyarısı çıkıyor. Düzenleme yok, salt okunur.
- [ ] Çalışma alanında "Değişiklikler (N)" düğmesi sohbetin yanında diff panelini açıyor, sağ paneli geçici gizliyor. Kabul et ve Reddet orada da çalışıyor, İnceleme sayfasıyla aynı listeyi gösteriyor. Dar pencerede düğme yok.

## 2. Ana sayfa ve ilk görev (gerçek model)

- [ ] Ana sayfada kutuya `app.py dosyasındaki selam fonksiyonunu ad yazdıracak şekilde düzelt` yaz, **Enter** ile gönder. Yeni sekme açılıyor, görev çalışıyor.
- [ ] **Shift+Enter** yeni satır ekliyor, göndermiyor.
- [ ] Çalışma alanında: "Sen" mesajı, ajan cevabı canlı akıyor, aşamalar (Analiz, Dosya okuma, Yazma...) sırayla ilerliyor, ilerleyen aşamada ✓.
- [ ] Ajanın **düşünce metni görünmüyor** (yalnızca cevap ve aşama adları). Bu bir güvenlik kuralı.
- [ ] Sağ panelde: dokunulan dosyalar, kullanım (token/maliyet), plan.
- [ ] Görev uzun sürerken **Durdur** çalışıyor; görev "Durduruldu" olarak bitiyor, pencere donmuyor.
- [ ] Pencere uzun görevde cevap verir kalıyor (sürükle, yeniden boyutlandır).

## 3. İzin kartı (en önemli güvenlik denetimi)

- [ ] Ajan dosya yazmak isteyince **izin kartı** çıkıyor ve ajan duruyor. Dosya **henüz değişmemiş** (editörde ya da `git diff` ile bak).
- [ ] Kartta **satır numaralı diff** var: silinen satır kırmızı ve `-`, eklenen yeşil ve `+`.
- [ ] **Reddet**: dosya değişmedi, ajan devam edip durumu anlatıyor.
- [ ] **İzin ver**: dosya yazıldı, ajan devam ediyor.
- [ ] **Oturum boyu**: aynı araç için bir daha sormuyor (yalnızca o oturum).
- [ ] İzin kartı beklerken pencereyi kapatmayı dene: görev temiz duruyor, kilitli süreç kalmıyor (Görev Yöneticisi'nde `Openhood` kalmamalı).
- [ ] Hiçbir yerde "sormadan çalış" ya da otomatik kabul seçeneği yok.

## 4. Çoklu oturum (sekmeler)

- [ ] Ana sayfadan ikinci bir görev başlat: **ikinci sekme** açılıyor, birincisi arka planda sürüyor.
- [ ] İzin bekleyen arka plan sekmesinin başlığında `?`, çalışanda `●` görünüyor.
- [ ] İki sekmede aynı anda görev çalışırken "Aynı klasörde başka bir oturum da çalışıyor" uyarısı görünüyor.
- [ ] Bir sekmede soru/izin cevaplamak **diğerini etkilemiyor**; mesajlar karışmıyor.
- [ ] Çalışan sekmeyi `×` ile kapat: onay soruyor, onaylayınca yalnızca o sekme duruyor, diğeri sürüyor.
- [ ] Sekmeye tıklayınca doğru sekmenin geçmişi geliyor.
- [ ] Kenar çubuğundaki "Son oturumlar"dan eski bir oturum aç: yeni sekmede devam ediyor; aynı oturuma tekrar tıklayınca **ikinci sekme açılmıyor**, mevcut sekme öne geliyor.

## 5. İnceleme sayfası

- [ ] Bir görev dosya değiştirdikten sonra **İnceleme (N)** sayısı doğru.
- [ ] Soldan dosya seç: yeni/değişti/silindi etiketi, `+N −N`, sağda diff.
- [ ] **Kabul et**: dosya listeden kalkıyor, diskteki dosya değişmiyor. Dosyayı elle değiştirince tekrar çıkıyor.
- [ ] **Reddet**: onay soruyor; onaylayınca yalnızca o dosya görevden önceki hâline dönüyor (`git diff` ve editörde doğrula). Yeni oluşturulmuş dosya siliniyor.
- [ ] Görev sürerken sayfa "Görev sürerken inceleme yapılmaz" diyor ve düğmeler yok.
- [ ] **Dikkat:** reddetme, ajan görevi başladıktan sonra senin elle yaptığın değişikliği de geri alır (bilinen sınır). Bunu bilerek dene ve beklediğin gibi mi karar ver.
- [ ] İkili dosya (örn. bir png) ve çok büyük dosya: "içeriği gösterilmiyor" yazıyor, çökmüyor.

## 6. Görevler sayfası

- [ ] "Şimdi": açık sekmeler ve durumları (`Çalışıyor`, `Senden bekliyor`, `Boşta`). Tıklayınca o sekmeye geçiyor.
- [ ] "Geçmiş": önceki görevler, sonuç simgesi, adım, süre, **maliyet** (gerçek modelde maliyet dolu olmalı; sahte modelde boş).
- [ ] Bir görevi Durdur'la kes: geçmişte "Durduruldu" görünüyor.
- [ ] Pencereyi görev ortasında zorla kapat (Görev Yöneticisi'nden sonlandır), sonra aç: o görev "Yarım kaldı" görünüyor.
- [ ] Geçmişteki göreve tıklayınca o oturum açılıyor.

## 7. Terminal sayfası

- [ ] Ajana `python --version` çalıştırtınca komut listede, çıktısıyla görünüyor.
- [ ] Sıfırdan farklı çıkış kodlu komut `✗`.
- [ ] Ajana arka plan işi başlattır (örn. `python -m http.server 8765` arka planda): "Arka plan işleri"nde `● j1` görünüyor, çıktı canlı güncelleniyor (saniyede bir).
- [ ] **İşi durdur**: onay soruyor, işi sonlandırıyor (`http://localhost:8765` artık yanıt vermiyor).
- [ ] Sayfada **komut yazılacak bir yer yok** (bilerek).
- [ ] Ajan işin çıktısını okuyabiliyor (sayfa çıktıyı çalmıyor): işi başlattıktan sonra ajana "sunucunun çıktısı ne" diye sor.

## 8. Hafıza sayfası

- [ ] Gerçek `.memory` olan projede aç: notlar klasörlere göre listeleniyor, başlıklar doğru.
- [ ] Arama kutusu: başlıkta ve not metninde arıyor; sonuç yoksa "Eşleşen not yok".
- [ ] Not Markdown olarak düzgün görünüyor (başlık, liste, kod). Not içindeki bağlantıya tıklayınca **hiçbir yere gitmiyor**.
- [ ] `.memory` olmayan klasörde: "Bu projede hafıza klasörü yok" yazıyor.
- [ ] Katmanı Ayarlar'dan aç: durum satırı değişiyor; `ctx` yoksa nedenini söylüyor.
- [ ] Gerçek notların frontmatter alanları başlık/özet için doğru okunuyor mu? Yanlışsa hangi alan adı olduğunu not et.

## 9. Ayarlar sayfası (gerçek model)

- [ ] Model listesi doluyor (bağlı sağlayıcıların modelleri). Başka bir model seç, **Uygula**: bir sonraki görev o modelle çalışıyor (Ana sayfadaki/oturumdaki etiket değişiyor).
- [ ] Düşünme düzeyi listesi modele göre doluyor; düzey desteklemeyen modelde liste kapalı ve nedeni yazıyor.
- [ ] Bir katmanı kapat/aç, **Uygula**: "Katmanlar: ..." sonucu çıkıyor; `≠` işareti varsayılandan farklı olanları gösteriyor.
- [ ] Görev sürerken sayfa kilitli.
- [ ] **Görünüm:** listeden başka bir tema seç, **Uygula**: bütün pencere (kenar çubuğu, kartlar, diff renkleri) hemen o temaya geçiyor, yeniden başlatmak gerekmiyor. Açık tema ve Kağıt temasında yazılar okunuyor.
- [ ] Temayı kapat-aç sonrası hatırlıyor; terminal sohbetinde `/theme` ayrı kalıyor (biri diğerini değiştirmiyor).
- [ ] İzin kartı açıkken tema değiştir: karttaki diff renkleri de yeni temaya uyuyor.
- [ ] Bağlantılar: bağlı olanlar `✓ bağlı`. **Anahtar değeri hiçbir yerde görünmüyor.**
- [ ] Ayarları değiştirip uygulamayı kapat-aç: model seçimi kalıcı mı (terminal sohbetiyle aynı ayar dosyası). Terminal sohbetinde `/status` ile aynı modeli gösteriyor mu?

## 10. Paketli exe

- [ ] `Openhood.exe` çift tıklayınca açılıyor (Python/uv kurulu **olmayan** bir makinede de dene; en değerli deneme bu).
- [ ] Açılış süresi kabul edilebilir (tek dosyalı exe ilk açılışta kendini açar).
- [ ] Windows SmartScreen uyarısı çıkıyor mu (imzasız exe: beklenir).
- [ ] Yukarıdaki 2–9 maddeleri exe'de en az bir kez geç (özellikle model listesi, izin kartı, terminal işi durdurma).
- [ ] Bilerek bozmak için: `~/.openhood` klasörünü yeniden adlandırıp aç: çökerse iletişim kutusu çıkıyor ve `~/.openhood/desktop-crash.log` yazılıyor.

## 11. Kapanış ve temizlik

- [ ] Pencereyi kapat: Görev Yöneticisi'nde `Openhood` ya da kalan `python`/`node`/sunucu süreci yok (özellikle arka plan işi başlattıysan).
- [ ] Görev sürerken kapat: süreç yarım kalmıyor; yeniden açınca o görev "Yarım kaldı".
- [ ] `~/.openhood/sessions` altında oturum kayıtları oluşmuş ve terminal sohbetinde `/resume` ile açılabiliyor.
- [ ] Proje klasöründe beklenmeyen dosya yok (`git status`): yalnızca ajanın izinle yazdıkları.

## Bilinen sınırlar (bulgu sayma, ama bilerek karar ver)

- Aynı klasörde iki sekme aynı dosyayı değiştirirse son yazan kazanır; yalnızca uyarı var, engel yok.
- İnceleme/reddetme tüm klasörü görev öncesi anlık görüntüyle karşılaştırır; elle değişiklik de geri alınabilir.
- Eski oturum açılınca Terminal sayfasında önceki komutlar yok (yalnızca yenileri).
- MCP ve eklenti listesi yok: projede MCP desteği yok, her zaman boş bir liste sahte olurdu.
- Proje listesi yalnız açtığın klasörleri hatırlar, klasörleri taramaz.
- Görev geçmişi, İnceleme ve Terminal etkin projeye ya da öndeki sekmeye göre çalışır, projeler arası toplam yok.
- Tema seçici yalnız Ayarlar'da; terminal sohbetinin temasından ayrı kaydedilir.
- Anahtar girme ve giriş yapma masaüstünde yok; terminalde `/connect`.
- Komut girişi yok (Terminal salt okunur), Hafıza salt okunur.
- Exe: kod imzası yok, yalnızca Windows 11 x64'te denendi.

## Bulgu kaydı

| Madde | Ne gördüm | Ne bekliyordum | Önem |
|---|---|---|---|
| | | | |
