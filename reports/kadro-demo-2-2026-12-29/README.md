# Kadro demo 2 — model advise → onay → gerçek görev (29 Aralık 2026)

**Amaç:** Yeni prompt + muhasebe değişikliklerinden sonra Kadro akışını baştan sona görmek: model advise ile kadro önerisi, onay, gerçek görev, canlı alt ajan, toplam maliyet/token/adım.
**Görev metninde operatör delegasyon yönlendirmesi yok** (önceki "kadronu kullan" cümlesi kaldırıldı).

## 1. Model advise (gerçek çağrı)

- Öneri: `POST /api/crew/propose` → `status: thinking` → `proposed` (~1 dk); öneren **glm-5.3**, öneri maliyeti **$0,0512**.
- Önerilen kadro:

| Rol | Model | Efor | Yedek |
|---|---|---|---|
| Lider | `opencode-go/glm-5.3` | high | `chatgpt/gpt-6-luna#high` |
| İşçi | `opencode-go/muse-ember-1.1` | high | — |
| Araştırmacı | `opencode-go/subq-savant-1.5` | low | — |
| Tasarımcı | `chatgpt/gpt-6.1-terra` | medium | `opencode-go/qwen3.7-plus` |
| Denetçi | `opencode-go/glm-5.3` | high | — |

- Kabul `POST /api/crew/apply` → **Kadro açık, sonraki görevden itibaren geçerli.** Öneri ekranı: `gorseller/01-model-advise-onerisi.png`; kabul sonrası: `gorseller/02-kadro-acik.png`.
- Tasarımcı kartında "kota okunamıyor" görünüyor (ChatGPT Plus plan kotası okunamıyor); diğer rollerde aylık ~iş sayısı var.

## 2. Görev ve koşu

- Proje: `~/Dev/agent-context-demo2` — `agent-context` `f5def5c` kopyası, tek commit (`39b3d09`), upstream düzeltmesi geçmişte yok.
- Görev (birebir):
  > kanka iki oturum aynı anda kapanınca hafıza kayıtları birbirine giriyor galiba: biri diğerinin üstüne yazıyor ya da iki ayrı kapanış aynı özetle çakışıyor. Kapanışlar sırayla yazılsın, farklı oturumların kayıtları birbirinden ayrı kalsın; bozuk yarım dosya da kalmasın. Testlerle doğrula, bir bakıver.
- Lider: `opencode-go/glm-5.3#high`; CLI/desktop sidecar üzerinden gerçek model; izinler otomatik "İzin ver"; oturum `e8597da2dc98`.

### Sonuç (JSONL ve UI birbirini doğruluyor)

| | Lider | Denetçi | Toplam |
|---|---:|---:|---:|
| Adım | 61 | 19 | **80** |
| Token | 2.591.293 | 456.722 | **3.048.015** |
| Maliyet | $0,9273 | $0,2142 | **$1,1414** |
| Süre | 10 dk 39 sn (duvar) | 2 dk 32 sn | 10 dk 39 sn |

- UI: başlıkta **adım 80 · 10 dk 38 sn**; Ray **Tutar $1.14**; Kadro sonu **Toplam 10 dk 38 sn · $1,141** (Lider $0,927 + Denetçi $0,214). `leader` + `crew` kırılımı ve toplam JSONL ile birebir tutuyor (`tokensPartial=false`, `costPartial=false`).
- Akış: lider kodu kendisi yazdı, kendisi test etti; **tek alt ajan açtı: Denetçi** (`glm-5.3#high`). İşçi, Araştırmacı, Tasarımcı çağrılmadı. Görev metninde yönlendirme yok.
- Denetçi raporu (yeni rol promptuyla): `verdict: pass`, `blocking: none`, `not checked: test/derleme koşularının bu ortamda tekrarı; Windows'ta çalışma-zamanı kilit davranışı`; bloklamayan not: `refreshIndex` kilidin dışında. 19 tur, 152,2 sn, $0,2142.
- Liderin finali: üç yarış bulundu (flush digest adı saniye hassasiyetli, capture-log append kilitsiz, Son-Oturum.md oku-değiştir-yaz kilitsiz, `os.WriteFile` yarım dosya riski); yeni `memlock*.go` + `writefile.go`, `close_race_test.go` (6 test); `go test ./...`, `go test -race`, `GOOS=windows go build` geçti; `.memory/facts/kapanis-kilidi.md` not edildi.

### Bağımsız doğrulama (bizim)

- `go test ./...` → tüm paketler geçti (cli 2,16 sn).
- Diff: 4 dosya değişti (+129/−63: `close.go`, `flush.go`, `handoff.go`, `index.go`) + 5 yeni dosya (`close_race_test.go`, `memlock.go`, `memlock_unix.go`, `memlock_windows.go`, `writefile.go`).
- Görseller: `gorseller/03-kadro-sonu.png`, `gorseller/04-calisma-sonu.png`.

## 3. Dürüst değerlendirme

- **Muhasebe çalışıyor:** bu koşuda başlık/ray/kadro toplamı gerçekten lider + denetçi toplamını gösteriyor; `$0,927` lider + `$0,214` denetçi = `$1,141`. Önceki "başlık sadece lideri gösteriyor" sorunu giderildi.
- **Yeni prompt yüklendi** (`task_started.instructions`: `layer subagents 2679 chars`, yeni cümleler mevcut; eski "then you edit" yok). Buna rağmen **GLM-5.3 bu bütüncül hata görevinde uygulamayı yine kendisi yaptı**, yalnız denetçi çağırdı. Yani prompt metni tek başına bu modelde delegasyon davranışını değiştirmedi; model görevi "küçük/yerel" olarak sınıflandırmış olabilir ya da yeni yumuşatılmış eşik ("signals, not thresholds") bu modelde solo eğilimi sürdürüyor. Bu tek koşu; neden olduğunu söylemek için karşılaştırmalı eval gerek.
- **Denetçi rol promptu çalışıyor:** rapor yapısı `verdict / blocking / not checked` alanlarıyla geldi; denetçi testleri çalıştıramadığını açıkça yazdı; liderin `go test` beyanına kanıt olarak güvenmediğini belirtti (tasarım gereği kanıt liderde).
- **Küçük UI/araç pürüzü:** lider `agent` çağrısında `title` alanını kullanmadı, "Title: ..." metnini prompt'a yazdı; kart başlığı `Title: Kapanış yarışı...` göründü. Prompt/şema netleştirmesi veya tool açıklaması iyileştirilebilir.
- **Karşılaştırma (n=1'ler):**

| Koşu | Süre | Adım | Token | Maliyet | Parçalar |
|---|---:|---:|---:|---:|---|
| Önceki, cümleli nudge | 14:48 | 147 | 6,07M | $1,23 | 6 (araştırmacı, işçi x3, denetçi x2) |
| Önceki temiz (eski prompt) | 6:44 | 65 | 2,68M | $1,14 | 1 (denetçi) |
| **Bu koşu (yeni prompt, temiz)** | **10:39** | **80** | **3,05M** | **$1,14** | **1 (denetçi)** |

Bu koşu eski temiz koşudan daha uzun/pahalı değil maliyet olarak aynı ($1,14) ama daha çok adım/token; kod farklı (bu kez `memlock` + `atomicWriteFile` + 6 test). Kalite kıyası için bağımsız inceleme/tekrar gerek.

## 4. Sıradaki adım

Astra'nın önerdiği gibi **delegasyon davranış evalları**: aynı görev setinde (küçük tek dosya, bütüncül hata, bağımsız çok dosya, geniş arama, UI, riskli değişiklik) yeni prompt/eski prompt ve farklı lider modelleriyle en az 3 tekrar; ölç: gereksiz delegasyon, kaçırılan paralel fırsat, dosya sahipliği ihlali, reviewer bulgu kapanışı, kalite/süre/maliyet. Bu koşu, "prompt değişti → davranış değişti" varsayımının bu modelde doğrulanmadığını gösteriyor.
