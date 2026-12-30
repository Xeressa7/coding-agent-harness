# Openhood

> *Open the hood*: kaputu açık kodlama ajanı. Eski adı `harness`; komut olarak `harness` da bir süre çalışır.

Büyük dil modeline dosya okuma, yazma, düzenleme, arama ve terminal araçları verip
bunları denetimli bir döngüde çalıştıran komut satırı uygulaması. Katmanlar tek tek
açılıp kapanır, modele giden her şey görünür. Tekirdağ Namık Kemal Üniversitesi
Bilgisayar Mühendisliği bitirme projesi.

Durum: çekirdek döngü, izin katmanı, 13 araç (varsayılan koşu), dokuz sağlayıcı, 24
ayarlanabilir katman, tam ekran ve sade sohbet, `-p` ile tek seferlik görev, canlı panel,
koşu incelemesi ve değerlendirme (`eval`) çalışıyor. Masaüstü arayüzü geliştirme aşamasında.
Güncel sunum akışı: [`docs/sunum/2026-12-16-demo.md`](docs/sunum/2026-12-16-demo.md).

## Kullanım

```sh
openhood                          # sohbet: terminalde tam ekran, boruda sade akış
openhood --plain                  # tam ekran yerine sade akış
openhood -p "soru"                # tek görev; yalnız cevap stdout'a
openhood -p "düzelt" --allow write_file --allow bash   # -p'de izin önceden verilir
openhood -p "görev" --auto        # düşünme seviyesi ve katman paketi görevden seçilir
openhood -p "görev" --output-format json    # json ya da stream-json; oturum kimliği çıktıda
openhood -p "devam et" --session <kimlik>   # önceki -p oturumuna devam
openhood -p "bu ne?" -i ekran.png           # görsel ekle (tekrarlanabilir)
openhood -c                       # bu projenin son oturumuna devam
openhood -r                       # açılışta geçmiş oturumlardan birini seç
openhood -m opencode-go/glm-5.3 --effort high   # yalnız bu koşu için başka model
openhood --anatomy bash           # katman paketi: raw, files, bash, full
openhood --permission-mode bypassPermissions    # sormadan çalış (dikkatli kullan)
openhood models [sağlayıcı]       # modeller ve düşünme seviyeleri
openhood sessions [--live]        # bu projenin oturumları; --live açık olanlar
openhood send <kimlik> "mesaj"    # açık oturuma mesaj yolla (--no-wait, --output-format json)
openhood eval -m opencode-go/glm-5.3 --anatomy files --anatomy bash -n 3   # deney
openhood eval --report <deney klasörü>   # biten deneyin özetini göster
openhood watch [--evals]          # canlı panel: kayıtlar tarayıcıda akar
openhood serve [-m ...]           # tarayıcıda sohbet (tek sayfa + WebSocket)
openhood inspect <kayıt>.jsonl --open    # koşu incelemesi (HTML) üret ve aç
openhood replay <kayıt>.jsonl     # kaydı terminalde yeniden oynat
openhood demo [--tui]             # sahte modelle hazır görev (sağlayıcı çağrısı yok)
openhood login | logout           # ChatGPT girişi terminalden (sohbette: /connect chatgpt)
openhood -V                       # sürüm
```

`-p` çıkış kodları: 0 bitti, 1 hata, 2 kullanım hatası (yanlış bayrak ya da değer), 3 adım sınırı,
4 izin reddedildi, 130 durduruldu.
`-m` sağlayıcı adıyla başlarsa sağlayıcı da değişir; OpenRouter'ın kendi `/`'lu model
adları için tam yol yazılır (`openrouter/openai/gpt-oss-120b`). `ask` ve `chat` eski
adlarıyla da çalışır. Geliştirirken komutların başına `uv run` eklenir;
`uv tool install -e .` ile `openhood` her klasörden çağrılır.

Model, düşünme seviyesi, katmanlar, üslup, tema, sağ panel ve düşünce görünümü seçimleri
kalıcıdır: bir sonraki `openhood` aynı seçimlerle açılır. İzin kipi kalıcı değildir:
`/permissions` ve Shift+Tab yalnız o oturum için geçerlidir, başlangıçta `--permission-mode` ile verilir.

### Sohbet komutları

`/` yazıp Enter aranabilir komut listesini açar; argümansız seçim komutları bir liste
açar (tam ekranda yazdıkça süzülür, sade akışta numaralı tablo). Bilgi komutları sohbete
yazılmaz, Esc ile kapanan bir pencerede açılır.

| Grup | Komutlar |
|---|---|
| Model ve bağlantı | `/model` (bağlı bütün sağlayıcıların modelleri tek listede), `/model advise` (deterministik kanıt paneli; `--rules` aynı panelin diğer adı; `draft <rol> <sağlayıcı/model[#efor]>` ve `compare` ile taslak, `apply` yalnız yan rolleri yazar, `apply main` ana model dahil; LLM taslağı yalnız açık `--propose` ile; `--yenile` benchmark karnesini tazeler), `/effort`, `/connect`, `/disconnect <ad>` |
| Katman ve davranış | `/anatomy` (katman menüsü; ya da `/anatomy +loop_guard`, `/anatomy -memory`), `/style` (cevap üslubu: varsayılan, kısa, anlatan), `/memory`, `/permissions` (her yazmayı sor ya da sormadan çalış), `/skills`, `/design` (mimari doküman rehberi), `/tools` |
| Oturum | `/sessions`, `/resume <arama>`, `/new` (`/clear`), `/undo` (son görevin dosya değişikliğini geri al), `/compact` (bağlamı özetleyip küçült), `/export [dosya]`, `/copy` |
| Bilgi | `/status`, `/usage` (`/cost`), `/diff`, `/deps` (bağımlılık denetimi, modelsiz), `/inspect`, `/watch`, `/help` |
| Görünüm | `/theme`, `/panel` (`/flow`), `/thinking` (`/thoughts`), `/exit` (`/quit`) |

`/watch` canlı paneli tarayıcıda açar: sohbet terminalde sürer, panel aynı kaydı okuyup
akıtır, onaylar terminalde verilir. Sekmeler: **Akış** (defter ve zaman çizelgesi; bir
satıra tıklayınca "model ne gördü", araç çıktısı ve fark), **Dosyalar** (hangi dosyaya
hangi adımda ne yapıldı), **Diyagram** (adımların akışı). Biten kayıt doğrudan açılır:
`openhood watch <kayıt>.jsonl`.

Temalar: koyu, açık, yüksek kontrast, renk körü, gece, kâğıt, fosfor, menekşe; kişisel
tema `~/.openhood/theme.toml` ile. `NO_COLOR` sade akışı renksiz yapar.

## Sağlayıcılar

| Ad | API | Kimlik |
|---|---|---|
| `chatgpt` | Responses (ChatGPT planı) | tarayıcıyla giriş |
| `openai` | Chat Completions | `OPENAI_API_KEY` |
| `anthropic` | Messages (resmi SDK) | `ANTHROPIC_API_KEY` |
| `openrouter` | Chat Completions | `OPENROUTER_API_KEY` |
| `deepseek` | Chat Completions | `DEEPSEEK_API_KEY` |
| `opencode` | OpenCode Zen; model başına Responses / Messages / Chat | `OPENCODE_API_KEY` |
| `opencode-go` | OpenCode Go aboneliği; aynı yönlendirme | `OPENCODE_API_KEY` |
| `ollama` | Chat Completions (yerel) | yok; adres `OLLAMA_HOST` |
| `lmstudio` | Chat Completions (yerel) | yok |

Kimlik sütunundaki ad, `/connect` ile girilen anahtarın kayıt adıdır; aynı adlı
ortam değişkeni tanımlıysa o geçerlidir. Yeni bir OpenAI uyumlu sağlayıcı `llm/providers.py` tablosuna bir satırdır. Sağlayıcı düşünce
özeti veriyorsa (Responses `reasoning.summary`, Claude `display: summarized`,
DeepSeek `reasoning_content`) sohbette canlı görünür, kayda ve incelemeye yazılır.

**OpenCode** tek anahtarla birçok sağlayıcının modelini sunar ama her modeli kendi
API biçimiyle konuşur: GPT/Grok Responses, Claude ve bazı Qwen/MiniMax modelleri
Anthropic Messages, geri kalanı Chat Completions. Hangi modelin hangi biçimle
gittiği [models.dev](https://models.dev) kataloğundan okunur (OpenCode da oradan
okur); katalog `~/.openhood/cache/` altında bir gün saklanır, ağ yoksa model
ailesine bakan kurallar kullanılır. Gemini modelleri (Google API biçimi) henüz
desteklenmez ve listede çıkmaz. Ücretsiz modeller yalnız OpenCode'un kendi
uygulamasında çalışır; Openhood gibi dış istemciler Zen bakiyesi ya da Go
aboneliği ister. `/model` listesi ve `openhood models opencode-go` her modelin biçimini gösterir.

## Anatomi, araçlar ve katmanlar

Anatomi, hangi araçların ve katmanların açık olduğunu söyleyen tek ayardır. Önce bir
**araç paketi** seçilir, üstüne katmanlar `+ad` ile açılır, `-ad` ile kapanır
(`bash+loop_guard`, `bash-memory`).

| Paket | Araçlar |
|---|---|
| `raw` | yok; Openhood cevaptaki adlı kod bloklarını dosyaya yazar |
| `files` | `read_file`, `list_dir`, `search`, `glob`, `write_file`, `edit_file`, `delete_file`, `update_plan` |
| `bash` | `files` + `bash`, `job_output`, `job_stop` |
| `full` | `bash` + `fetch_url` |

Ürün varsayılanı `bash+tool_guidance+skills+context_prune+output_spill+tool_call_fallback+compaction+loop_guard`
paketidir. Bu koşuda modele 13 araç gider: `bash` paketinin 11 aracı, `ask_user` ve
`skill`. `subagents` katmanı açılınca `agent`, `agent_output`, `agent_stop` da gelir.
`bash` paketinin kendisi değiştirilmez; deneylerin tabanıdır. Her koşu
`TaskStarted.fingerprint`'e talimat ve araç şemalarının özetini yazar: aynı parmak izi =
modele aynı ayar gitti.

Okuma, arama ve plan araçları sormadan çalışır; yazma, komut ve ağ araçları izin ister
(çalışma dizini dışı reddedilir). `.git`, `.openhood`, `.agents` ve `.claude` altına yazma,
"oturum boyu" izni verilmiş olsa bile her seferinde sorulur. `bypassPermissions` kipinde hiçbir
şey sorulmaz: bu klasörler ve çalışma dizini dışı da dahil. Her araç ne yapacağını ve sonucunu kayda yazar.

Katmanlar `/anatomy` menüsünde gruplu görünür (grup adları ve sırası menüyle aynıdır, `tests/test_readme.py` bunu denetler):

| Grup | Katman | Varsayılan | Ne yapar |
|---|---|---|---|
| Bağlam yönetimi | `context_prune` | açık | Eski araç sonuçlarını nota çevirir |
|  | `compaction` | açık | Dolan bağlamı özetleyip küçültür |
|  | `output_limit` | açık | Çok uzun araç çıktısının ortasını keser |
|  | `output_spill` | açık | Uzun çıktıyı dosyaya yazar |
|  | `memory` | kapalı | Hafıza notlarını göreve ekler |
|  | `model_roles` | kapalı | Yan işler kendi modelinde çalışır |
| Araçlar | `tool_guidance` | açık | Okuma ve düzenleme sonucunu netleştirir |
|  | `persistent_cwd` | açık | Komutlar arasında `cd` hatırlanır |
|  | `ask_user` | açık | Belirsiz işte sana soru sorar |
|  | `skills` | açık | Skill listesini modele verir |
|  | `subagents` | kapalı | Başka ajanlara iş verir |
|  | `subagent_worktrees` | kapalı | Alt ajan kendi çalışma ağacında çalışır |
|  | `hooks` | kapalı | Çağrı öncesi ve sonrası komut çalıştırır |
|  | `tool_call_fallback` | açık | Metne yazılan araç çağrısını çalıştırır |
|  | `design_guide` | kapalı | Mimari dokümanı aşama aşama yürütür |
| Güvenlik ağları | `loop_guard` | açık | Tekrarlanan çağrıda uyarır, sonra durdurur |
|  | `test_guard` | kapalı | Testten doğrulama silinirse uyarır |
|  | `finish_check` | kapalı | Bitirmeden önce doğrulamayı sorar |
| Talimat | `agents_md` | açık | Proje talimat dosyasını (`AGENTS.md`, yoksa `CLAUDE.md`) ekler |
|  | `environment` | açık | Klasör, sistem ve git durumunu bildirir |
|  | `narrow_scope` | kapalı | En dar yerde düzeltmeyi ister |
|  | `scope_focus` | kapalı | İsteğin dışına çıkmamayı ister |
|  | `prompt_refine` | kapalı | Mesajı göndermeden netleştirir |
| Deney | `minimal_prompt` | kapalı | Kısa deney talimatı kullanır |

Talimat ya da araç metnini değiştiren katmanlar sağlayıcının istem önbelleğini sıfırlar;
menü bunu söyler. Her araya giriş `HarnessIntervened` olayı olarak kayda geçer; `/usage`,
inceleme sayfası, canlı panel ve `openhood eval` "Openhood kaç kez müdahale etti"
sorusunu buradan sayar.

### Deney: `openhood eval`

`tasks/` altındaki her görev (`task.md` + `repo/` + gizli `tests/`) her varyantla
(model × anatomi) `-n` kez koşulur, gizli testlerle puanlanır. Tekrarlar iç içe koşar
(önce her şeyin 1. tekrarı), yarıda kesilen deney de dengeli kalır. Özet: geçme oranı
ve %95 Wilson aralığı, "bitti" diyen koşu sayısı (geçmekten ayrı), ortalama adım, süre,
token, önbellek payı, araç hatası, müdahale ve tekrar okuma. Her koşunun kaydı
`~/.openhood/evals/<deney>/runs/` altındadır; `--watch` deneyi canlı izletir.
`--headroom <results.jsonl>` koşmadan model yönlendirme payını hesaplar.

## Sohbet ve görev sonrası inceleme

Etkileşimli terminalde sohbet Textual tabanlı **tam ekran** açılır: düz bir akış, altta
sabit mesaj editörü, altında durum satırları (proje ve dal, model, bağlam doluluğu, izin
kipi). Mesajın yanında rol başlığı yoktur; senin satırın `›` ile başlar, araçlar tek
satırdır (başlarken `● ad …`, bitince sonuca döner), onaylar akışta yerinde sorulur. `--plain`
ya da stdin/stdout'un terminal olmaması sade akışı seçer; orada EOF ya da `/exit` çıkar.

Sağ panel `/panel` ile seçilir (Ctrl+B sıradakine geçer; seçim kalıcıdır). Varsayılan
**kapalı**; `summary` plan, dokunulan dosyalar ve oturum ölçülerini, `flow` her olayı ayrı
satır olarak gösterir. 100 sütundan dar terminalde panel kendiliğinden gizlenir.

Klavye:

- **Enter** gönderir; yeni satır **Ctrl+J** ya da satır sonunda `\` + Enter. Shift+Enter
  yalnız gelişmiş klavye protokolü olan terminallerde (kitty, WezTerm, foot, Ghostty) ayrıdır.
- **Esc** çalışan görevi durdurur. **Ctrl+C** sırayla: seçili metni kopyalar, çalışanı
  durdurur, taslağı siler; boştayken art arda iki kez basılırsa çıkar. **Ctrl+Q** ya da `/exit` çıkar.
- **Ctrl+T** tema, **Ctrl+B** panel, **Shift+Tab** izin kipi, **Ctrl+O** araç çıktısını
  aç/kapa, **Ctrl+R** istem geçmişinde ara, **Ctrl+G** mesajı dış düzenleyicide yaz,
  **Ctrl+End** ya da "En alta" son yanıta döner. PageUp/PageDown ve fare tekerleği kaydırır.
- **Ctrl+V** panodaki metni ya da görseli yapıştırır (Linux'ta `wl-paste` ya da `xclip`).
  Kopyalama (`/copy`, seçip Ctrl+C) OSC 52'ye ek olarak `wl-copy`/`xclip` ile de yazar,
  çünkü VTE tabanlı terminaller OSC 52'yi yok sayar.

Kısayollar `~/.openhood/keybindings.json` ile değişir: `{"panel": "f2", "quit": "ctrl+q,ctrl+d"}`.
Adlar: `quit`, `stop`, `interrupt`, `panel`, `theme`, `permissions`, `output`, `history`,
`editor`, `latest`, `page_up`, `page_down`; değer Textual tuş adıdır (virgül: birden çok tuş).

**Görsel ekleme.** Panoda metin yoksa Ctrl+V görseli ekler; görsel dosyasını terminale
sürükleyip bırakmak da ekler (tırnaklı, `file://` ya da kaçışlı boşluklu yollar tanınır);
tek görevde `-p ... -i ekran.png`. PNG, JPEG, GIF ve WebP kabul edilir (tür ilk baytlardan
anlaşılır), görsel başına sınır 5 MB. Ek mesajda `[Görsel 1]` etiketi olarak görünür. Baytlar
mesaja yazılmaz: görsel `~/.openhood/attachments/` altına kaydedilir, mesaj ve kayıt yalnız
yolu taşır; `/resume` görselleri geri yükler. Görsel okumayan modelde mesaj gönderilmez,
taslak korunur ve durum satırı `/model` önerir.

Model çalışırken yazdığın mesaj araya girer: ajan onu bir sonraki adımda görür. Görev
mesajı almadan biterse aynı metin sıradaki görev olur. Bilgi ve görünüm komutları iş
sürerken hemen çalışır; modeli, katmanı, üslubu ya da izin kipini değiştirenler sıraya
girer. Model `ask_user` ile soru sorarsa soru akışa düşer, cevabı alt editörden yazarsın.
Adım sınırına gelince ajan araçsız son bir çağrıyla kapanış raporu yazar: ne yapıldığı, ne
kaldığı, neyin doğrulanmadığı görünür. Ani kapanışta bitişsiz kayıt **yarım** sayılır.

Sağlayıcının verdiği düşünce özeti `/thinking` ile seçilen görünümde çıkar: `folded`
(varsayılan; tek satır, tıklayınca açılır), `open` ya da `hidden` (çizilmez; kayıtta ve
incelemede kalır). Cevap Markdown olarak akarak çizilir.

### İnceleme

JSONL olayları geldikçe saklanır; her görev sonunda bütün oturumun HTML anlık görüntüsü
yazılır. `/inspect` son görüntüyü açar; `openhood inspect <kayıt>.jsonl --open` herhangi
bir kaydı açar (`--output yeni.html` ile hedef seçilir; var olan dosya ezilmez). HTML yereldir;
sunucu, internet ya da harici kaynak gerektirmez. `openhood replay` aynı kaydı terminalde
oynatır. Sayfada: özet kutuları; kayıttan çıkan bulgular (sürenin ne kadarı model ya da
izin beklemesi, en uzun adım, geçmişin yeniden gönderilmesi ve önbellek, hatalar, değişen
dosyalar); model, araç ve izin şeritli zaman çizelgesi; adım başına yeni ve tekrar girdi
tokenı; plan ve dosya tablosu. Ham olay kaydı her görevin altında kapalı durur. Dosya başına
token **tahmindir** (≈); adım toplamları sağlayıcının ölçümüdür. Eksik ölçüm `—` görünür,
sıfır değildir; kısmi kullanımdan tam toplam üretilmez. Para maliyeti ve gizli düşünce
metni gösterilmez.

**Gizlilik:** JSONL ve HTML, istem ve dosya içeriği gibi hassas bilgiler içerebilir;
otomatik gizli veri maskelemesi yoktur. Paylaşmadan önce kontrol et. **Tamamlandı**,
modelin araç istemeyi bıraktığı anlamına gelir; testlerin geçtiğinin kanıtı değildir.

## Mimari

Dört katman, yukarıdan aşağı. Üstteki alttakini kullanır, tersi yasak:

```
cli/            Ön yüz: kullanıcıyla konuşur, çekirdeğin olaylarını ekrana çizer
core/           Agent çekirdeği: döngü, izin, bağlam, kayıt; arayüzden habersiz
llm/  tools/    Model adaptörleri ve araçlar; birbirinden bağımsız
environments/   Komutların çalıştığı yer (yerel makine; ileride Docker)
messages.py     Herkesin konuştuğu ortak veri tipleri
```

Kural `pyproject.toml` içindeki import-linter sözleşmesinde tanımlıdır ve
`tests/test_architecture.py` tarafından her test koşumunda denetlenir.

`tasks/` dört katmanın dışındadır: her alt klasör bir değerlendirme görevi
(başlangıç durumu + gizli testler), biçimi `tasks/README.md`'de anlatılır.

## Geliştirme

Gereken tek araç [uv](https://docs.astral.sh/uv/):

```sh
uv sync                     # sanal ortamı ve bağımlılıkları kur
uv run pytest               # testler (katman kuralı dahil)
uv run ruff check           # lint
uv run ruff format --check  # biçim
uv run pyright              # tip kontrolü (strict)
```


### Masaüstü uygulaması (geliştirme aşamasında)

`desktop-ui/` içinde Electron + React + TypeScript arayüzü var; Python tarafı gizli
`openhood sidecar` komutu. Henüz kararlı değil. Denemek için:

```sh
cd desktop-ui && npm install && npm run build
npx electron . --dev-sidecar --demo      # sahte modelle; gerçek model için --demo'suz
```

Paketleme (`packaging/Sidecar.spec`, `npm run dist`) ve elle deneme listesi:
`docs/electron-gecis-plani.md`, `docs/masaustu-elle-deneme.md`.
