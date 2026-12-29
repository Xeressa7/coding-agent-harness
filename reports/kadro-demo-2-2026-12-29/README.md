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

## 5. Lider neden uygulamayı kendisi yaptı? (log kanıtı)

Liderin step 7 reasoning'inden birebir:
> "Delegation decision: This is a cohesive, multi-file but focused change (~4 files + lock helpers + tests). I could do it myself — I'm the lead with tools. The instructions say substantial/risky → one worker. **This is moderately substantial. But I have full context already; handing over requires a big brief. Cost-wise: I can implement directly; it's maybe 200 lines. I'll do it myself, then have a reviewer sub-agent review.**"

Yani görevi "küçük" görmedi; "moderately substantial" dedi. Yeni prompt'taki "benefit outweighs hand-over cost" cümlesi liderin kendi takdirine alan açtı; elinde bağlam olduğu ve brif maliyeti yüksek olduğu için kendi yazmayı seçti. Bu, önceki H2 hipotezinin doğrudan kanıtı. Prompt tek başına bu modelde davranışı değiştirmiyor; brif şemasını tool'a koymak (hand-over maliyetini düşürmek) veya Orchestrated modda yazma iznini kısıtlamak gerekebilir.

## 6. Model advise neden bu dağılımı verdi?

- `POST /api/crew/propose` öneriyi **mevcut ana model** glm-5.3'e yaptırıyor; kod model seçmiyor, aday listesini modele veriyor (`core/crew_proposal.py`). ChatGPT bağlı ve aday listesinde **tüm ChatGPT modelleri `main` ve `reviewer` için `suitable: true`**; yani "GPT lider olamaz" gibi bir kod kısıtı yok.
- ChatGPT modelleri için `tasks_per_month: null` (plan kotası okunamıyor); prompt'ta "subscription, quota not readable, uses Nx of plan" olarak listeleniyor. Plus plan "küçük" olduğu için öneri modeli bu modelleri yüksek yükü olan lider/denetçiye koymuyor; gerekçede GPT 6.3 Astra için "76 kat", GPT 6.2 Sol için "19 kat" tüketim yazıyor.
- GPT ailesinden **Terra'yı tasarımcı** seçmesinin nedeni görsel girdi/uygunluk tercihi (tasarımcı görüntü alabilmeli; Terra görsel anlamada güçlü bulunmuş). Diğer GPT modelleri de adaydı; sadece bu role uygun görüldü.
- Denetçi kuralı yalnızca **"işçiden farklı model ailesi"**: aday listesinde `muse-ember-1.1` modelleri `suitable: false` ("İşçiyle aynı model ailesinden, denetçi farklı olmalı."), ama lider GLM-5.3 ile aynı aile olan GLM-5.3 `suitable: true`. Bu yüzden işçi Muse Ember olunca denetçi yine GLM-5.3 seçiliyor; lider de GLM-5.3 olduğunda denetçi **liderle aynı model** oluyor. Bu demo'da kodu lider yazdığı için "bağımsız denetçi" taze bağlam ama aynı model ailesi; gerçek bağımsızlık için kural "işçi ve liderden farklı aile" olmalı (prompt + `fact_against` seviyesinde).

## 7. Astra'nın rol/efor eleştirisi

Brif ve cevap: `astra-rol-efor-brifi.md`, `astra-rol-efor-cevabi.md`. Özet:
- **Hüküm:** Kullanıcı büyük ölçüde haklı; gerekçe metinleri zayıf, effort seçimi denetimsiz, kadro optimizasyonu eksik. Sistem "iyi kadro seçtiğini kanıtlamaktan çok, seçtiği kadroya ikna edici görünen gerekçeler üretiyor."
- **Metin ihlalleri:** Liderde "en yetenekli model" üstünlük iddiası (kendi kuralımıza aykırı), "76x" riskinin Plus kotası yetmezliği kanıtı gibi sunulması, GLM'nin lider+denetçi yükünün %10 değil %20 oluşu; işçide "kodun yarısını yazar" (rol yükü ≠ kod payı) ve GLM-5.3 Flash'ın karşılaştırılmaması; araştırmacıda 4M context'in araştırma kalitesi ölçüsü gibi kullanılması, rakiplerin zaten 1M context'i olması; tasarımcıda "Plus sınırı yetecektir" (kota okunamazken kanıtsız) ve "görsel anlamada üstün" iddiası; denetçide liderle aynı model olması, "başka üretici" ile "başka aile" karıştırılması.
- **Alternatif kadro:** Lider GLM-5.3 high; İşçi Muse Ember null; Araştırmacı HY4 Flash null; Tasarımcı Qwen 3.8 Flash null; Denetçi DeepSeek V4.1 Flash null (SubQ büyük repo analizinde; GPT Sol Plus riski kabul edilirse denetçi adayı).
- **Effort policy:** Rol modeli seçmemeli; doğrulanmış yetenek listesine dayanan politika: normal/karmaşık → Lider medium/high, İşçi medium/high, Araştırmacı low/medium, Tasarımcı medium/high, Denetçi medium/high; liste boşsa null, uydurma değer yok, kullanıcı tercihi öncelikli.
- **P0:** Effort doğrulaması; kota okunamazken kapasite garantisi veren gerekçeyi engelle; reviewer hem lider hem işçi ailesinden farklı olsun (kod seviyesinde, aday yoksa açık uyarılı istisna); "only NOT FOR forbids" çelişkisini gider.
- **P1:** Aynı model/plan havuzunun ortak kota hesabı; relative cost'u mutlak kapasiteye çevirme; yapılandırılmış gerekçe (destekleyen aday verisi, rol bağlantısı, en güçlü alternatif, somut dezavantaj, belirsizlikler); self-selection'ı görünür kıl.
- **Puanlar:** Gerekçe doğruluğu 4/10, model-rol uyumu 6/10, bağımsızlık 4/10, kota muhakemesi 4/10, effort güvenilirliği 2/10.

## 8. Astra P0 uygulaması ve yeni model advise önerisi (29 Aralık 2026)

Uygulananlar:
- `core/crew_proposal.py`: kota okunamayan sağlayıcıda `yetecek/yeter/rahat yeter/bol bol yeter/yeterli olacak/dayanır/dayanacak` gibi kapasite garantisi veren gerekçe reddediliyor (fallback dahil; "yetmez/yeterli değil" kabul); desteklenmeyen effort mesajı "null only (the model lists no levels)" ile ayrıştırıldı; reviewer ve reviewer fallback, hem **lider** hem **işçi** ailesinden farklı olmaya zorlanıyor (üçüncü aile yoksa işçi kuralına düşüyor; hiç alternatif yoksa açık istisna).
- `cli/desktop/crew.py`: reviewer adaylarında `CREW_SAME_AS_LEADER`, `CREW_SAME_AS_WORKER`, `CREW_SAME_AS_BOTH` nedenleri; `_row_efforts` sabit seviyesi olmayan sağlayıcılarda modelin kendi seviyelerini gösteriyor.
- `prompts/crew_proposal.md`: "NOT FOR + zorunlu rol/effort/kota kuralları" çelişkisi giderildi; reviewer "hem işçiden hem liderden farklı aile"; effort politikası (null varsayılan; lider/worker/reviewer medium, karmaşıkta high; researcher low, karmaşıkta medium; designer medium; uydurma seviye yok); kota okunamıyorsa garanti yok; "en yetenekli/üstün" gibi kanıtsız üstünlük yasağı; researcher için context'in tek başına kalite olmadığı notu.
- Testler: yeni prompt/effort/kota/reviewer-aile/aday testleri; tam pytest **2956 passed, 24 skipped**; ruff temiz.

Yeni öneri (`model-advise-p0-sonrasi.json`): öneren glm-5.3, 20 sn, $0,0196.
| Rol | Model | Effort | Aylık ~iş | Gerekçe (özet) |
|---|---|---|---:|---|
| Lider | chatgpt/gpt-6-luna | medium | ? (okunamıyor; risk açıkça yazılmış) | En yavaş tüketenlerden; "ne kadar kaldığını okuyamıyoruz, sınırın yetip yetmeyeceğini öngöremem"; Astra alternatifi kat kat hızlı |
| İşçi | opencode-go/muse-ember-1.1 | medium | 450 | Kodlama alt görevleri; bu ay 130 görev hakkı; DeepSeek'in hakkı biraz daha az |
| Araştırmacı | opencode-go/subq-savant-1.5 | low | 295 | Uzun metin okuma + araç çağıran akıl yürütme; Hy4.1 flash'ın okuyabildiği metin daha kısa |
| Tasarımcı | opencode-go/minimax-m3.1-flash | medium | 74 | Görsel+video, ayarlanabilir düşünme; Hy4.1'de orta seviye yok |
| Denetçi | opencode-go/claude-haiku-5-5 | medium | 73 | İşçi ve lider ailesinden farklı; hızlı/hafif; DeepSeek'te orta seviye yok |

- Gözlem: reviewer artık liderle aynı değil (GPT lider, Muse işçi, Claude Haiku denetçi); GPT lider olabiliyor; kota okunamazken garanti verilmiyor. Researcher hâlâ SubQ seçildi ama gerekçe artık yalnız context değil, araç çağıran akıl yürütme ve büyük metin okumaya bağlanmış; yine de "4M context = daha iyi araştırma" varsayımı performans verisiyle kanıtlanmış değil. Tasarımcı/denetçide "orta seviye yok" gerekçeleri aday effort listelerinden geliyor; model seçim kalitesi hâlâ sezgisel, gerçek benchmark/ölçüm yok.
