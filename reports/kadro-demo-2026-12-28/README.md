# Kadro — uçtan uca gerçek koşu (28 Aralık 2026)

Bu klasör, Openhood'un kadro akışını (`Kadro öner` → onay → görev → alt ajanlar → denetim) gerçek bir projede, gerçek modellerle gösteren kabul denemesinin kaydıdır. Görseller başsız Chrome ile, `desktop-ui` arayüzü üzerinden alındı; videoda "İş başında" sekmesinin zaman aralıklı kareleri var.

## Ortam

- Makine: `heimdall` (Hermes'in test makinesi). Laptop'taki `~/.openhood` kimlikleri kopyalandı: ChatGPT (`chatgpt.json`, plan `plus`) ve OpenCode (`auth.json` → `OPENCODE_API_KEY`). Sidecar bağlantıları: **ChatGPT bağlı**, **OpenCode Zen bağlı**, **OpenCode Go bağlı**.
- Proje: `agent-context` (Go) — `~/Dev/agent-context-demo`. Taban: `f5def5c` kopyası (gerçek düzeltme üst depoda `1eaf74b`). Git geçmişi tek başlangıç commit'i olarak kuruldu.
- Kod: `feat/kadro-demo` dalı = `main` + `feat/crew-ui` + `feat/crew-propose` birleşimi. Çakışmalar (`cli/copy.py`, `cli/desktop/crew.py`) çözüldü; `232 passed, 1 skipped` (kadro/desktop testleri), `desktop-ui` build temiz.
- Modeller (kadro kabulünden sonra): ana model/lider `opencode-go/glm-5.3` (high); işçi `muse-ember-1.1` (high); araştırmacı `subq-savant-1.5` (high); tasarımcı `qwen3.8-flash` (medium); denetçi `glm-5.3` (high).

## 1) Küçük görev — lider tek başına yaptı

- Görev: "hafıza haritası çok büyük olunca kırpılıyor; en alttaki kişisel hafıza referansı da kesiliyor… referans hep kalsın, toplam çıktı bağlam bütçesini aşmasın."
- Sonuç: 200 sn, 18 adım, **$0,22**, 508.789 token. `go vet` + `go test ./...` geçti; kişisel referansı koruyan test eklendi.
- Kadro görünümü: **"Bu görev bölünmedi"** — küçük işi lider kendisi yaptı. Ekran: `gorseller/ek-ilk-gorev-tek-basina.png`.

## 2) Kadro önerisi (model advise)

- Öneren: `opencode-go/deepseek-v4.1-flash`; maliyet **$0,0111** (6.130 girdi, 16.930 çıktı token).
- Kartlar: Lider `glm-5.3` (high, yedek `chatgpt/gpt-6.2-sol`), İşçi `muse-ember-1.1`, Araştırmacı `subq-savant-1.5`, Tasarımcı `qwen3.8-flash`, Denetçi `glm-5.3`. Beş hayvan çizimi (karga, karınca, rakun, bukalemun, baykuş) kartlarda.
- `Kadroyu kabul et` sonrası: `Kadro açık, sonraki görevden itibaren geçerli`; `model_roles` + `subagents` katmanları açıldı; ayarlara roller yazıldı.
- Görseller: `01-kadro-bos.png`, `02-kadro-onerisi.png`, `03-kadro-acik.png`.

## 3) Büyük görev — alt ajanlar işi gerçekten yaptı

**Görev (kullanıcı ağzından):** "kanka iki oturum aynı anda kapanınca hafıza kayıtları birbirine giriyor galiba: biri diğerinin üstüne yazıyor ya da iki ayrı kapanış aynı özetle çakışıyor. Kapanışlar sırayla yazılsın, farklı oturumların kayıtları birbirinden ayrı kalsın; bozuk yarım dosya da kalmasın. Bu işi tek başına yapma, kadronu kullan: araştırmacı önce baksın, işçi düzeltsin, denetçi kontrol etsin. Testlerle doğrula, bir bakıver."

**Akış (İş başında):**

| # | Parça | Model | Görev | Sonuç |
|---|---|---|---|---|
| 1 | Araştırmacı | `subq-savant-1.5` | Kapanış yarış analizi | ✓ 2 dk 02 sn · ~$0,029 |
| 2 | İşçi | `muse-ember-1.1` | Kapanış yarış düzeltmesi | ✓ 2 dk 02 sn · ~$0,016 |
| 3 | Denetçi | `glm-5.3` | Kapanış yarış düzeltmesi denetimi | ✓ 2 dk 46 sn · ~$0,384 |
| 4 | İşçi | `muse-ember-1.1` | Denetim bulgularının uygulanması | ✓ 1 dk 30 sn · ~$0,017 |
| 5 | İşçi | `muse-ember-1.1` | Geri alınan değişikliklerin yeniden uygulanması | ✓ 23 sn · ~$0,010 |
| 6 | Denetçi | `glm-5.3` | Kapanış düzeltmesi son denetim | ✓ 1 dk 23 sn · ~$0,190 |

- Toplam: **888 sn (14 dk 48 sn)**; **lider 39 adım / 1.486.239 token**, alt ajanlarla birlikte **147 adım / 6.069.260 token** (araştırmacı 519.565, işçi üç turda 3.140.567, denetçi 597.022 + 325.867); lider oturumu **$0,59**, **alt ajanlar dahil ~$1,23** (kadro toplamı). Denetçi iki geçişte ~$0,574 (toplamın ~%46'sı): $0,384 + $0,190. Lider ~$0,589; araştırmacı $0,029; işçi üç turda $0,043.
- Tasarımcı hiç çağrılmadı (arayüz değişmiyor); izin kartları otomatik "İzin ver" ile 19 kez geçildi (`08-izin-karti.png`).
- Lider ara notu: "Kilitleme/atomik yazma altyapısı yok gibi; yazmalar doğrudan `os.WriteFile`. Araştırmacıyı işin başına koyuyorum." Sonrasında işçiye "Kapanış yarış düzeltmesi", denetçiye "Kapanış yarış düzeltmesi denetimi" verdi; denetçi blokoyan bulgu bulamadı, iyileştirme önerileri için işçiyi tekrar çalıştırdı, sonra son denetimi yaptı.
- Şeffaflık notu (liderin son cevabından): mutasyon denemesi sırasında hatalı bir `git checkout` işçinin 4 dosyadaki değişikliğini sildi; işçi yeniden uyguladı, denetçi sıfırdan doğruladı.

**Sonuç (bağımsız doğrulama):** `~/Dev/agent-context-demo` içinde 6 dosya değişti + 2 yeni dosya (`fslock.go`, `fslock_test.go`), toplam **+656 / −13**. `go vet ./...`, `go test ./...` ve `go test -race ./go/internal/cli/` bu makinede tekrar koşuldu ve geçti.

- Değişenler: `go/internal/cli/close.go`, `flush.go`, `global_bootstrap.go`, `handoff.go`, `index.go`, `init.go`; yeni `fslock.go` (hafıza kökü başına `.ctx-lock`, `O_EXCL` + poll, bayat kilit devralma, PID korumalı bırakma), `fslock_test.go`.
- Çözüm özeti: hafıza kökü başına kilit; `close/index/flush/handoff` yazmaları sıralı; ağır işler kritik bölüm dışında; her yerde `atomicWriteFile` (`tmp + Sync + rename`); pending dosya adına oturum anahtarı ve `-2/-3` çözümü.

Görseller: `04-is-basinda-arastirmaci.png`, `05-is-basinda-isci.png`, `06-is-basinda-denetci.png`, `07-is-basinda-final.png`, `09-calisma-final.png`, `10-inceleme.png`.

Video: `kadro-akis.mp4` — "İş başında" sekmesinin 4 saniyelik karelerinden 8 fps zaman aralıklı kayıt (24 sn).

## 4) Temiz koşu (cümlesiz) — aynı görev, aynı kadro, taze kopya

- Görev metni aynı; yalnızca **"Bu işi tek başına yapma, kadronu kullan: araştırmacı önce baksın, işçi düzeltsin, denetçi kontrol etsin."** cümlesi yok. Proje `f5def5c` kopyası (`~/Dev/agent-context-temiz`), aynı kadro ve ana model (`glm-5.3`, high), aynı otomasyon.
- **Sonuç:** Lider kodu kendisi yazdı, testleri kendisi koşturdu; yalnızca son denetim için **1 parça** açtı: Denetçi `glm-5.3` (10 adım, 1 dk 44 sn, $0,210). Kadro görünümü: **"İş 1 parçada bitti"**; çağrılmayanlar: İşçi, Araştırmacı, Tasarımcı.
- Süre **6 dk 44 sn** (404 sn); **lider 55 adım / 2.374.074 token**, denetçiyle birlikte **65 adım / 2.681.487 token**. Lider $0,928, denetçi $0,210, toplam **$1,138**; 39 izin. Görsel: `gorseller/11-temiz-is-basinda.png`.
- 9 dosya **+534 / −8**: yeni `closewrite.go` (134), `closewrite_unix.go` (45), `closewrite_windows.go` (52), `closewrite_test.go` (248); değişen `close.go`, `flush.go`, `handoff.go`, `index.go`, `SPEC.md`. `go vet ./...` ve `go test ./...` bu makinede tekrar koşuldu: geçti.
- Denetçi Windows'ta 2 hata buldu (kilit dosyası silinmeden kapanıyordu; yok-yol hatası bekletiyordu), lider düzeltti. 5 yeni test (paralel 8 kapanış, paralel 3 oturum, aynı damga, kapı edin/bırak).
- **Karşılaştırma:** cümleli koşu 6 parça / 14:48 / 147 toplam adım (lider 39) / 6,07M toplam token (lider 1,49M) / $1,23; temiz koşu 1 parça / 6:44 / 65 toplam adım (lider 55) / 2,68M toplam token (lider 2,37M) / $1,14.
- **Token tuzağı:** Oturum özeti (`tokens`, `steps`) alt ajanları saymıyor; ekranda temiz koşu "daha çok token/adım" gibi görünür ama gerçek toplamda cümleli koşu daha çok: 6,07M vs 2,68M token, 147 vs 65 adım. İşçi tek başına 3,14M token yaktı ama ucuz modelde yalnız $0,043 tuttu; maliyetin neredeyse tamamı glm-5.3'ün (lider + denetçi) token'ı.
- **Yorum:** "kadronu kullan" dikte edilince lider 6 parçaya bölmüştü. Kendi kararıyla ürünün `prompts/subagents.md` kuralına göre geniş aramayı ve düzenlemeyi kendi yaptı, bitmiş işi denetçiye verdi. Yani 6 parçalı dağılım doğal davranış değil, prompt müdahalesinin sonucuydu.

## Bulgular / notlar

- **Demo müdahalesi (önemli):** Görev metnindeki "Bu işi tek başına yapma, kadronu kullan: araştırmacı önce baksın, işçi düzeltsin, denetçi kontrol etsin" cümlesi ürün metni değil, operatörün eklediği yönlendirmedir. Ürünün kendi lider talimatı (`prompts/subagents.md`) bölme kuralını zaten veriyor: bağımsız dosya değişiklikleri, geniş arama gerektiren düzenlemeler, bitmiş ve önemsiz olmayan değişiklikler için parça aç; soru, küçük/tek dosyalık veya birbirine bağımlı adımlarda tek başına yap. Bu yüzden bu koşu, bölünmenin kendiliğinden olup olmadığını kanıtlamaz; cümlesiz temiz koşu yukarıda (§4): lider 1 parça açtı, gerisini kendi yaptı. İlk küçük görevde de lider tek başına çalışmıştı (ürünün "küçükse bölme" kuralına uygun).
- Küçük görev (tek dosyalık hata) kadroya bölünmedi; lider kendisi yaptı. Bölünme için işin gerçekten çok parçalı olması gerekiyor (ya da kullanıcı açıkça istemeli).
- Öneri kalitesi iyi: model, ChatGPT Plus sınırına dikkat ederek Go modellerini seçti; yedek olarak ChatGPT'yi yazdı.
- Arayüz notu: "İş başında" listesi sona kaydırıldığı için final ekranında 1–2. kartlar görünmüyor; tek ekranda 6 parçanın tamamı görünmüyor (ekran görüntüsünde 3–6 arası var).
- Maliyet alanı: oturum başlığındaki `$0,59` alt ajanları içermiyor; kadro toplamı `$1,23`. Rapor ikisini de veriyor.
- İzin kartları: 19 kez tek tek "İzin ver" gerekti. Oturum boyu izin seçilirse akış daha az kesintili olur.
- İlk görevde olduğu gibi bu görevde de kalıcı hafıza notu yazılamadı (`ctx-write` denendi, repoda `.memory` kökü yok).
