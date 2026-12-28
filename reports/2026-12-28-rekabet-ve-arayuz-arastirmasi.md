# Openhood — rakip özellik ve arayüz araştırması

**Tarih:** 28 Aralık 2026 · **Hedef:** `main` @ `f1d1b83` (+ açık PR #13 ve uzak dallar)
**Yöntem:** 6 paralel araştırma ajanı (Claude Code, Codex, açık kaynak TUI'ler, diğer ticari CLI'lar, editör gömülü ajanlar, UI/UX desenleri) resmî doküman ve sürüm notlarını 28 Aralık 2026'da taradı ([arastirma dosyaları özeti](#sınırlar-ve-doğrulanamayanlar)); Openhood tarafı bu oturumda kaynak kodu, tasarım belgesi ve ekran görüntüleriyle denetlendi. Dışarıdan gelen her iddia numaralı kaynak taşır; Openhood hakkındaki ifadeler kod ve dokümandan doğrulandı.

> **Not:** Projenin `.memory` hafıza reposu 28 Aralık'ta laptop'tan (`~/Dev/coding_harness/.memory`) rsync ile bu makinedeki repoya alındı (`~/Dev/coding-agent-harness/.memory`, 46 not + git geçmişi). Rapor bu notlarla çapraz kontrol edildi; vizyon etkisi §1.5'te. `.memory` gitignore'lu ve GitHub'da yok; oraya gönderilmemeli.

## 1. Kısa sonuç

- Pazar 2026'da **komuta merkezine** yakınsadı: oturum rayı, paralel ajanlar, worktree, oturum içi diff inceleme, izin profilleri ve kalıcı thread'ler artık standart.[8][20][37][38] Openhood'un "gösterge paneli" yönü bu eğilimin tersi değil, tam ortası; fark, kararları kart yığını yerine çizgi, satır ve rayla okunur kılmak.
- Openhood'un **altyapısı güçlü ve özgün**: 24 açılıp kapanan katman, 13 araç, 9 sağlayıcı, JSONL oturumlar, `-p json/stream-json`, `inspect`/`replay`/`watch`/`eval`, crew, çevrimdışı çalışabilme, Türkçe arayüz. Rakiplerin hiçbirinde bu katman görünürlüğü ve deney düzeneği aynı biçimde yok.
- **Eksikler ürün yüzeyinde ve ekosistemde.** Pazar standardına göre en kritik altı boşluk: (1) izin motoru ve kipler, (2) plan modu + onay kapısı, (3) MCP istemcisi, (4) OS sandbox + sır maskeleme, (5) inceleme (hunk kabul/ret, satır yorumu, kelime bazlı diff, commit/PR), (6) konuşma rewind/fork. **Ancak proje hafızası bu listenin bir kısmını (MCP, plugin, bulut...) bilinçli olarak kapsam dışı bırakıyor; asıl filtre §1.5'te.**
- **UI'da hedef tasarım ile kod arasında sapma var.** `DESIGN.md` Sade/Kaput anahtarını `Ctrl+K`'ye veriyor; kodda `Ctrl+K` komut paleti. Adım şeridi, dört gösterge (PR #13'te), Katmanlar ve Çıktılar sayfaları, parça bazlı inceleme, "Depoya işle", danışman ve görsel yapıştırma henüz yok. `docs/gorseller/` eski mor tasarımı gösteriyor.
- **Keşfedilebilirlik ve durum dili zayıf.** Başlık çubuğunda yalnız Çalışma/İnceleme sekmeleri var; Terminal, Dosyalar, Çizelge, Kaput ve Karşılaştırma yalnız palet veya bölünmüş görünümden açılabiliyor. Oturum satırı durum + başlık + değişen sayısından ibaret; sektör standardı olan "son eylem + süre + branch/worktree + maliyet" yok.
- Sektörün ortak şikâyetleri (onay yorgunluğu, mod-politika ayrışması, okunaksız diff, görünmeyen bağlam/maliyet, kaybolan oturum) Openhood için **ayrıştırıcı fırsat**: İzin Defteri, karar günlüğü rayı, yakıt satırı ve "son incelemeden beri" tabanı.

## 1.5 Vizyon ve teslim filtresi (`.memory` notları)

İlk taslak yalnız repo ve dokümanlarla yazılmıştı; notlar gelince öncelikler üç noktada netleşti:

- **Ürün genel amaçlı coding agent değil, şeffaf harness.** `.memory/decisions/seffaf-harness-vizyonu.md`: "bunu Claude Code/Codex yerine kullanmazsın; onların içinde ne olduğunu görmek ve hangi katmanın sonuca ne kadar katkı verdiğini ölçmek için kullanırsın." Dört parça: katmanlı çekirdek, trace + replay, dış harness röntgeni (Codex önce), web paneli. **Teslim Ocak ortası; Ocak ilk hafta poster.**
- **Özellik kabul testi var.** `.memory/decisions/urun-ilkeleri.md`: adı ne yaptığını söyler, tek cümlede derdini çözer, öğrenmeden işe yarar, etkisi gösterilebilir, çekirdeğe dokunmadan sökülür; `/help` tek ekrana sığar. Değerli özellikler arasında `/plan`, `/cost` göstergesi, `/undo`, otomatik kontrol, takılma tespiti, `/notes`, `/review` sayılıyor. Yani Claude/Codex'teki her özellik hedef değil.
- **Kapsam kararı:** `.memory/tasks/OPEN.md` ve `.memory/decisions/esitlik-tabani.md` (7 Ara): Ocak ortasına kadar sıra "önce ham harness"; **MCP, web_search, Codex röntgeni kapsam dışı**; taban hedefi OpenCode'a yakınlık (eşitlik pilotu). Gerekçe: "standartın altındaki harness'ta katman etkisi genellenmez." Arayüz kararı `.memory/decisions/masaustu-arayuz-web.md` (15 Ara): Qt değil web + Electron, gösterge paneli kimliği, Sade ve Kaput açık ("jüri ekranı") kipleri.

**Sonuç — boşluklar iki kümeye ayrılır:**

1. **Vizyonu ve teslimi doğrudan besleyenler (şimdi):** jüriye gösterilecek gösterge paneli (DESIGN.md sapmalarını kapatmak), Harness rayı/karar günlüğü, bağlam–maliyet–katman görünürlüğü, kabul testinden geçmiş `/plan`, `/review`, `/cost` eksikleri, Çizelge/geri alma ve inceleme, gerçek kabul denemesi.
2. **Eşitlik tabanı / ikinci dönem (ayrı karar ister):** MCP, plugin, OS sandbox, bulut, IDE/ACP, agent view, i18n. Bunlar 7 Aralık planında açıkça kapsam dışı; rapor onları "pazarın standardı" olarak listeler, "bu dönem yapılacak" olarak değil. Karar değişirse sıra §5'te.

## 2. Openhood bugün nerede? (kod doğrulaması)

Araştırma briflerindeki tabanla kod arasındaki farklar düzeltilerek:

| Alan | Durum | Not |
|---|---|---|
| Araçlar | 13 varsayılan (bash paketinin 11'i + `ask_user` + `skill`); `agent`/`agent_output`/`agent_stop` katmanla | `apply_patch` yok; yazma `write_file`/`edit_file`/`delete_file` |
| Katmanlar | 24 katman, paketler: raw/files/bash/full | Varsayılan `bash+tool_guidance+skills+context_prune+output_spill+tool_call_fallback+compaction+loop_guard` |
| Sağlayıcılar | 9: ChatGPT OAuth, OpenAI, Anthropic, OpenRouter, DeepSeek, OpenCode, OpenCode Go, Ollama, LM Studio | Bedrock/Vertex/gateway yok |
| İzin | Yalnız `default` ve `bypassPermissions`; çalışma dizini dışına yazma reddi; `.git/.agents/.claude` koruması | Orta kipler yok (bkz. §3) |
| Checkpoint / geri alma | **Var:** görev başına dosya anlık görüntüsü, `/undo`, `Checkpoints.changes/revert/restore_to`, masaüstünde Çizelge | Eksik olan: konuşmayı geri sarma, fork, "buradan özetle", tur bazlı rewind |
| İnceleme | Dosya bazlı kabul/red, diff görüntüleme, kaynak dosya geri getirme | Hunk kabul/ret, satır yorumu, kelime bazlı diff, `git commit`, PR yok |
| Plan | `update_plan` aracı ve masaüstünde plan satırı | Salt-okunur plan modu ve onay kapısı yok |
| Hooks | `hooks` katmanı + `trust-hooks` | Olay seti rakiplerden dar; MCP hook yok |
| Skills | `SKILL.md` keşfi, modele ad+açıklama listesi, `skill` aracı, `/skill` çağrısı | Paketleme/marketplace yok; özel slash komut dosyası yok |
| Hafıza | agent-context (`ctx`) katmanı, harita + dosyaya dokununca not | Otomatik çıkarım/pekiştirme yok; masaüstünde salt okunur |
| Alt ajan | `subagents`, `subagent_worktrees`, crew (5 rol, canlı parça) | Kullanıcıya açık worktree, agent view, fork/side chat yok |
| Oturum | JSONL, `/resume`, `-c`, `-r`, `send`, `-p json/stream-json`, `inspect`, `replay`, `watch`, `eval` | Fork, arşiv, kuyruk, paylaşım, dışa aktarma (masaüstü) yok |
| Masaüstü | Electron + React + FastAPI sidecar; 7 görünüm, ayarlar, palet, bildirim, tek hood teması (koyu/açık) | Görsel yapıştırma, MCP, parça inceleme, oto-güncelleme yok |
| TUI | Textual tam ekran + sade akış; 8 tema, görsel `-i`, `/copy`, `/export`, `@` dosya ve `/` komut önerisi | Statusline/kişisel kısayol/Vim modu yok |
| Erişilebilirlik | Masaüstünde `:focus-visible`, aria etiketleri | Ekran okuyucu düz metin modu yok |
| Diğer | `serve` (tarayıcı), `watch` canlı panel, `eval`, `scorecard`, `deps` | LSP, IDE/ACP, web/mobile, bulut, i18n, oto-güncelleme yok |

## 3. Özellik boşlukları

Öncelik: **P0** günlük güven/akış; **P1** ekosistem/ölçek; **P2** genişleme.

### P0 — güven ve günlük akış

1. **İzin motoru ve kipler.** Claude Code'un altı kipi var: `default`, `acceptEdits`, `plan`, `auto` (sınıflandırıcı), `dontAsk`, `bypassPermissions`; kural dosyası `allow/ask/deny` kaynaklarıyla listeleniyor, onayda yorum ve "auto'ya geç" seçeneği çıkıyor.[1] Codex sandbox modunu (read-only/workspace-write) onay politikasından ayırıyor; izin profilleri, komut öneki kuralları ve ayrı AI reviewer ("Approve for me") sunuyor.[9][10] OpenCode `{action, resource, effect}` kuralları (allow/deny/ask, son eşleşen kazanır), oturum bazlı autoaccept ve ret nedeni kabul ediyor.[22] Gemini dört mod + policy engine,[30][33] Qwen beş mod + sınıflandırıcı[34] kullanıyor. Kiro otomatik onaylanan aksiyonu "Approved for you" etiketiyle gösteriyor.[47] **Openhood'da `default` her şeyi sorar, `bypassPermissions` her şeyi açar; arası yok.** Öneri: `acceptEdits`, `plan`, `dontAsk` ve isteğe bağlı `auto` kipleri; araç/desen bazlı `allow/ask/deny` kural dosyası; onay diyaloğunda kapsam (bu kez / bu önek / bu dosya / bu oturum / proje) ve "neden soruyor" satırı; okunabilir bir **İzin Defteri** (etkin kurallar, kaynağı, son kullanımı, geri alma).

2. **OS seviyesi sandbox + sır maskeleme.** Codex macOS Seatbelt, Linux/WSL2 bubblewrap+seccomp, Windows MXC ve alan adı allow/deny ağ proxy'si kullanıyor; ağ varsayılan kapalı.[10] Gemini Docker/Podman/Seatbelt/gVisor, Qwen bwrap/Landlock sunuyor;[32][36] Factory, Zed ve Kilo'da da sandbox var.[39][44][59] Crush, araç çıktısını modele gitmeden token/parola maskeliyor.[29] **Openhood'un çalışma dizini sınırı sandbox değil**; kabuk ve ağ için OS düzeyi sınır ve çıktı redaksiyonu yok. Öneri: opt-in bwrap/Landlock; ağ politikası; "sandbox reddetti" olayını Harness rayına yaz; çıktıda bilinen sır biçimlerini maskele.

3. **Plan modu ve onay kapısı.** Claude `plan` kipi salt okunur araştırma yapar, planı yan panelde/ editörde gösterir, "auto ile uygula / tek tek onayla / planlamaya dön" seçenekleri sunar.[1] Codex `/plan` ve `Shift+Tab` döngüsü,[16] Gemini plan modu ve `ExitPlanModeDialog`,[30] Qwen plan kipi[34] benzer. Cline Plan/Act toggle'ıyla araçları kısıyor,[42] Kiro spec dosyaları (`requirements/design/tasks`) üretiyor,[69] Devin kalıcı Markdown plan dosyası yazıyor,[49] Warp `/plan` akışını sürümlüyor.[68] **Openhood'da plan yalnız `update_plan` aracı; uygulamadan önce durup onaylatma yok.** Öneri: `/plan` + `--plan`; yazma/komut kısıtı; planı kalıcı belge olarak sakla; onay sonrası Code'a geçir.

4. **MCP istemcisi.** Claude, Codex, OpenCode, Crush, Gemini, Qwen, Cline ve Kilo'nun tamamında MCP standart;[5][11][21][58] stdio + HTTP/SSE, OAuth, araç bazlı izin, `/mcp` yönetimi var. **Openhood'da hiç yok; ekosistemin kapısı bu.** Öneri: önce stdio + HTTP istemcisi, araç keşfi, izin kipi entegrasyonu, `/mcp` listesi ve proje güveni.

5. **İnceleme ve geri alma (tek yüzey).** Rakiplerde hunk bazlı kabul/ret ve diff içi yorum var: Warp hunk atlama + toplu yorum + refine,[40] Kiro Accept/Reject/Chat inline,[47] Crush izin popup'ında yan yana diff ve Allow / Allow for session / Deny veriyor,[27][28] Codex review pane (Unstaged/Staged/Commit/Branch/Last turn, satır yorumu, hunk stage/revert),[14] Cline/Kilo/Zed/Copilot'ta checkpoint + diff review.[41][45] Amp diff'te yinelenen blokları ayıklıyor,[60] kullanıcılar kelime bazlı diff istiyor.[53] Claude 100 checkpoint'e kadar `/rewind` (kod / konuşma / ikisini geri al / buradan özetle) sunuyor;[2] Gemini checkpoint + üç seçenekli rewind,[31][57] OpenCode snapshot + `/undo`/`/redo`[23] veriyor. **Openhood'da dosya bazlı kabul/red ve görev başına checkpoint var; hunk, satır yorumu, kelime diff'i, konuşma rewind'i, fork ve `git commit`/PR yok.** Öneri: Değişiklikler'e "bu adım / tüm oturum" ayrımı, hunk aksiyonları, yorum, toplu "incelemeyi gönder"; Çizelge'yi "son incelemeden beri" tabanı ve "sohbeti geri al" seçeneğiyle tamamla.

6. **Git-native akış: commit ve PR.** Openhood inceleme sekmesi dosyayı eski hâline döndürüyor ve kabulü gizliyor; depoya işleme ve PR adımı yok. Rakiplerde Codex review pane + `/review` + GitHub/GitLab yorumu,[14] Aider otomatik commit ve `/undo` (git-native),[67] Warp Code Review + Interactive Review[40] var. Öneri: onaylı değişiklikler için "Depoya işle" (mesajlı) ve `gh pr create`; PR yorumlarından oturuma köprü.

### P1 — ekosistem ve ölçek

7. **Plugin / özel araç / özel komut / marketplace.** Skills ve hooks zaten var; eksik olan manifest, paketleme, kurulum, keşif. Codex plugin'leri skill+MCP+hook+UI paketliyor;[12] Codex 14 yaşam döngüsü olayıyla hooks sunuyor.[15] OpenCode plugin API'si (TUI/GUI kancaları), Crush plugin'leri, Gemini/Qwen extension'ları, Kilo marketplace'i var.[43][21][12] Öneri: önce kullanıcı tanımlı araç ve `/komut` dosyası, sonra paketlenebilir eklenti.

8. **IDE / ACP + LSP.** OpenCode, Crush, Gemini, Qwen, Cline ve Kilo ACP ile editörlere bağlanıyor;[61][62] Copilot LSP araçları veriyor.[46] Openhood'un kendi eklentisi yok; ACP server eklemek VS Code/JetBrains/Zed'e tek protokolle girmenin en ucuz yolu. LSP opsiyonel farklılaştırıcı (OpenCode V2 bilinçli kaldırdı); önce tanılama + definition/references.

9. **Paralel ajan yönetimi.** Claude'un agent view'ı (Needs input / Working / Completed grupları, peek/attach, sayaç) ve agent teams'i;[3] Codex`in worktree akışı ve `/agents`'ı;[13] Cursor'ın ızgara düzeni, Qwen'in Agent Teams/Arena'sı var.[37][63] Factory masaüstünde canlı önizleme + noktaya yorum sunuyor.[48] Openhood'da subagent + worktree katmanı ve crew var ama kullanıcı yüzeyi yok. Öneri: oturum rayında worktree/branch ve çakışma etiketi; Kaput'ta oturum ızgarası; `/agents` benzeri komut merkezi; side chat/fork/kuyruk-steer.

10. **Kod inceleme hattı ve PR.** Claude `/code-review` (bulguları önem derecesiyle sınıflar, düzeltmeyi aynı oturumda uygular), Codex `/review` + review pane + `@codex review`, Warp Code Review gibi akışlar günlük iş parçası.[14][40] Openhood'un `inspect`/`eval`'i güçlü; eksik olan oturum sonrası **değişiklik inceleme** ve PR'a taşıma.

11. **Uzaktan/bulut/web-mobil (P2'ye de yazılabilir).** Codex Cloud + mobil + host handoff,[17] Claude web/mobil + Remote Control,[7] Amp URL'li thread'ler,[38] Cursor cloud agents[37] sunuyor. Tam bulut pahalı; ara adım: aynı oturumu tarayıcıdan izleme/yönlendirme (`serve` var), HTTP daemon + eşleştirme kodu, SSH remote workspace.

12. **TUI/masaüstü olgunluğu ve dağıtım.** Qwen'in preset/komut statusline'ı,[35] Codex'in `/theme`, `/keymap`, `/vim`, `/statusline`, `/tui` (scrollback/fullscreen), `/raw` seçenekleri,[64] OpenCode'un tüm tuş atamaları JSON dosyasında,[26] OpenCode'un 63 dili ve ekran okuyucu modu,[24] Claude'un düz metin ekran okuyucu modu,[6] otomatik güncelleme[25] ve doctor var. Openhood'da: statusline yok, kısayol özelleştirme yok, otomatik güncelleme yok, tanılama komutu yok, masaüstü tek tema (bilinçli karar), TUI'de 8 tema var.

13. **Hafıza olgunluğu ve özel ajan kişilikleri.** Claude/Codex'te otomatik hafıza ve `/memories`,[66] Copilot'ta araç kısıtlı custom agent'lar[70] var. Openhood'da `memory` katmanı ve salt okunur Hafıza sayfası var; aday üret → onayla → uygula döngüsü ve masaüstünde düzenleme yok.

14. **Kod tabanı indeksi / repo map ve arka plan ergonomisi.** Aider'ın tree-sitter repo map'i[67] ve Codex'in büyük diff'lerde "özet + aç" ihtiyacı[54] somut dersler. Openhood'da `job_wait`/desen bekleme yok; görsel girdi CLI'da `-i` ile var, masaüstünde yok;[18] `apply_patch` yok.

### P2 — uzun vade

Agent teams / dynamic workflows,[3] SDK / app-server protokolü,[19] i18n (Qwen çok dilli,[24] OpenCode 63 dil),[24] oturum paylaşımı (Amp thread URL'leri),[38] gömülü tarayıcı/computer use,[18] zamanlanmış görevler / goal,[17] kurumsal politika ve telemetri. **Yapılmaması gerekenler:** Claude'un 60 araçlık setini kopyalamak (bağlam maliyeti),[65] 24 katmanlı yalınlığı ayar/plugin labirentine çevirmek, tek tema ve Türkçe arayüz kararlarını bozmak. Yeni yetenekler katman olarak eklenmeli.

## 4. Arayüz araştırması

### 4.1 Sektör desenleri (2026)

- **Komuta merkezi / durum panosu:** Claude agent view'ı oturumları "Needs input / Working / Completed" gruplarında, sayaçlarla ve peek/attach ile gösteriyor;[3] Claude Desktop Code sekmesi panelleri sürükle-bırakla yerleştiriliyor.[4] Cursor 3'ün Agents Window'u sekmeli/ızgara düzeni, tam ekran sekme ve kompakt sohbet getirdi.[37] Pazarda ortak şikâyet "hangi ajan takıldı, hangisi onay bekliyor?" sorusunun sekmeler arasında kaybolması.
- **Kademeli otonomi:** Claude'un altı kipi,[1] Codex'in sandbox+approval ayrımı,[9] OpenCode'un allow/deny/ask kural motoru,[22] Qwen/Gemini mod döngüleri[33][34] ve Kiro'nun "Approved for you" etiketi[47] aynı ihtiyacın farklı adları. Kritik nokta: ekrandaki mod ile gerçek politika ayrışmamalı; kullanıcılar Claude Desktop'ta Auto moddayken terminalin hâlâ onay istemesinden ve effort'ın sessizce düşmesinden şikâyetçi.[51][53]
- **Kapsamlı onay:** Onay diyaloğu niyet + risk + kapsam + ret nedeni taşımalı. Codex komut öneki kuralı yazdırıyor,[16] Gemini dosya/komut/MCP sunucusu bazında kalıcı izin veriyor,[33] OpenCode reddederken neden yazdırıyor,[22] Claude yorum alanı açıyor.[1]
- **Diff inceleme ürünün merkezinde:** Warp dosya kenar çubuğu + hunk atlama + toplu yorum + refine akışıyla en olgun inceleme deneyimini sunuyor;[40] Kiro hunk başına Accept/Reject/Chat inline veriyor;[47] Codex review pane kapsam seçici (Unstaged/Staged/Commit/Branch/Last turn) ve hunk stage/revert içeriyor.[14] Kullanıcılar uzun satırlarda kelime bazlı diff ve "Next Change" istiyor.[53]
- **Yakıt göstergesi:** Warp bağlam %, segment kırılımı ve otomatik özetleme sunuyor (gösterge %20 altında gizleniyor — eleştiri);[50] Claude `usage` ve `/context` veriyor.[2]
- **Plan kalıcı bir artifact:** Kiro'nun spec dosyaları,[69] Devin'in repo dışındaki plan dosyası[49] ve Claude'un plan onayı[1] planı sohbet içinde kaybolan metin olmaktan çıkarıyor.
- **TUI anatomisi:** transcript + composer + footer + overlay'ler ortak; çözülmemiş üçlü native scrollback ↔ flicker'sız akış ↔ uygulama içi zenginlik. Kopyalama ve tmux/SSH hâlâ ortak zayıflık.[55] Codex native scrollback'e geçmiş ekliyor,[64] OpenCode tam ekran alternate buffer kullanıyor.[56]
- **Erişilebilirlik:** Claude düz metin ekran okuyucu modu + daltonize tema,[6] OpenCode 63 dil + ekran okuyucu modu.[24] Buna karşın Claude Code'da onay istemlerinin görsel olduğu ve ekran okuyucuya ulaşmadığı bir hata raporu var.[51]
- **Oturum kalıcılığı:** Kayıp oturum hâlâ sektörün açık yarası: Claude/Codex/Cursor'da "transcript diskte ama UI göstermiyor" vakaları var.[52] Kalıcı kimlik, dışa aktarma, arşiv ve "kayıp oturumları tara" ekranı güven verir.

### 4.2 Openhood arayüzünün bugünkü durumu ve sorunları

**Güçlü yönler (korunmalı):** kendi kimliği (gösterge paneli, Martian Mono + Instrument Sans, dik köşe, kehribar kama, kendi simge takımı), "Harness neye karıştı" rayı, Sade/Kaput hedefi, adım şeridi fikri, sağlayıcı kartları, Çizelge (checkpoint) ve A/B katman denemesi, Ctrl+K paleti, bildirim, Türkçe üslup disiplini (`copy.py`).

**Somut sorunlar (kod + ekran görüntüsü taraması):**

1. **Hedef tasarımla sapma.**
   - `DESIGN.md` §5 Sade/Kaput anahtarını `Ctrl+K`'ye bağlıyor; kodda `Ctrl+K` komut paletini açıyor (`App.tsx:113`). `DESKTOP_TERM_MODE_SADE/HOOD` metinleri var ama hiçbir yerde kullanılmıyor. İki kip anahtarı ve adım şeridi yok.
   - Ray satırının yerinde açılması ve dört gösterge (Bağlam, Model, Tutar, Geri alma) `main`'de yok; açık PR #13 (`feat/masaustu-gostergeler`) bunu getiriyor, henüz birleşmedi.
   - `DESIGN.md`'deki **Katmanlar** sayfası (seçili katman paneli, Wilson aralığı, deneme başlat) ve **Çıktılar** sayfası yok; Ayarlar'da yalnız katman checkbox'ları var.
   - İnceleme'de parça bazlı Kalsın/Geri al, parça açıklaması ve "Depoya işle" yok (`ChangesView.tsx` dosya bazlı).
   - Ayarlar'da danışman bloğu yok (`core/advisor.advise` çekirdekte var, arayüze bağlanmamış); kategoriler Model/Görünüm/İzinler/Katmanlar/Bağlantılar'dan ibaret. "İzinler" kategorisi yalnız sabit metin gösteriyor.
   - Masaüstünde görsel yapıştırma yok; Terminal/Dosyalar/Hafıza salt okunur; otomatik güncelleme yok.
2. **Gezinme ve keşfedilebilirlik.**
   - `TitleBar.tsx` yalnız iki sekme gösteriyor: Çalışma, İnceleme. Terminal, Dosyalar, Çizelge, Kaput, Karşılaştırma yalnız komut paletinden ya da bölünmüş görünüm seçicisinden açılabiliyor; görünür giriş yok. Rail'de yalnız Görevler, Ayarlar ve çalışma klasörü plakası var; Hafıza/Özelleştirme/Projeler yalnız palette.
   - Komut paleti 2 aksiyon (Yeni görev, Bağlantı ekle) + sayfalar + görünümler + oturumlardan ibaret; model/efor/tema/katman/izin değiştirme aksiyonları, `/` komutları, `?` kısayol haritası yok. `Ctrl+,` ayarlar taslakta var, kodda yok.
3. **Composer ve akış.**
   - Çalışırken composer tamamen kilitleniyor (`disabled={... session.running && !asking}`); araya girme (steer) veya mesaj kuyruğu yok. TUI'de araya girme var; masaüstünde yok.
   - `@` dosya bahsi, `/` komut menüsü, istem geçmişi ve görsel yapıştırma yok; model/efor yalnız Ayarlar'dan değişiyor.
4. **Durum dili ve oturum rayı.**
   - Oturum satırı yalnız durum noktası + başlık + değişen dosya sayısı taşıyor (`Rail.tsx`); son eylem, süre, branch/worktree, maliyet yok. Gruplar `running/waiting/idle/recent/pinned`; "İnceleme bekliyor" ile "Bitti" ayrımı yok.
   - Aynı durum farklı yerlerde farklı sözcüklerle: rayda grup etiketi, başlıkta `L("DESKTOP_TAB_STATE", state)` etiketi, tooltip'ler. Tek sözlük yok.
   - Oturum arşivi, dışa aktarma ve "kayıp oturumu tara" ekranı yok.
5. **Okunabilirlik ve yoğunluk.**
   - Uzun başlıklar hem ray satırında hem başlık çubuğunda üç noktayla kesiliyor; `title` ipucu var ama dar kolonlarda bağlam kaybı sürüyor (özellikle 1440 px ve altı).
   - `DiffView.tsx` yalnız satır bazlı renk + `+`/`−` gösteriyor; kelime bazlı vurgu, satır kaydırma/katlama, hunk ayracı, "tüm dosya / sadece diff" yok. Uzun satırlarda ve nesir dosyalarında inceleme zor.
   - Sohbet içindeki araç satırları tek satır özet + katlanmış Keşif; tam diff yalnız İnceleme'de. Adım başına maliyet süre yalnız Kaput'ta.
6. **Boş durumlar ve ilk açılış.**
   - İlk açılışta sağlayıcı yoksa bağlantı penceresi açılıyor (iyi). Ana sayfada 5 sayaç + kart ızgarası var; örnek görevler ve sağlayıcı kartları var. Ancak Sade mod için kısa bir tur, güven/çalışma klasörü onayı ve "son incelemeden beri" gibi yönlendirmeler yok.
7. **Belge ve ekran görüntüsü bakımı.**
   - `docs/gorseller/masaustu-*.png` eski mor, yuvarlak köşeli arayüzü gösteriyor; yeni hood tasarımının ekran görüntüleri yalnız `feat/masaustu-gostergeler` dalında (PR #13).
   - `docs/electron-gecis-plani.md` başlığı "Aşama 0 bitti, devam kararı bekliyor" diyor; aynı belge Aşama 1–6'nın bittiğini yazıyor — durum satırı güncellenmemiş.
8. **Erişilebilirlik ve klavye.**
   - `:focus-visible` ve aria etiketleri var (iyi). Ekran okuyucu için düz metin modu, canlı bölge duyuruları, `?` kısayol haritası, kısayol özelleştirme ve `aria-live` yok.
   - E/O/R ve 1–3 kısayolları var; yazarken yanlışlıkla izin cevaplamayı önleyen yarım saniyelik sessizlik PR #13'te geliyor.
9. **Mimari/teknoloji riski.** OpenCode masaüstünü Rust/Rune'a taşıdı ve resmî olarak "100× hızlı, %40 küçük" iddia ediyor.[25] Electron/React bu yarışta ağır kalma riski taşıyor; en az web istemcisi/eşleştirme, orta vadede native kabuk değerlendirilmeli.

### 4.3 Openhood için UI önerileri

Mevcut kimliği bozmadan, kart eklemeden:

1. **Oturum rayı = durum panosu:** `Bekliyor / Çalışıyor / İnceleme / Bitti / Hata`; her satırda son eylem, süre, branch/worktree, değişen dosya sayısı, maliyet. "Bekliyor" en üstte, kehribar kama ile işaretli. Sade'de tek satır, Kaput'ta ikinci satır.
2. **İzin Defteri + onay yorgunluğu sayacı:** etkin kurallar, kapsamı, kaynağı (varsayılan/kullanıcı/proje), son kullanımı, geri alma; rayaltında "bu oturumda 14 onay, 7'si aynı komut" satırı.
3. **Onay diyaloğu:** "Ne yapacak / Ne etkiler / Neden soruyor" + komut/diff + kapsam seçimi + isteğe bağlı ret notu. Otomatik onaylanan aksiyonlar "senin için onaylandı" etiketiyle ayrılsın.
4. **Değişiklikler'de iki katman:** "Bu adım" / "Tüm oturum" + "son incelemeden beri" filtresi; hunk kabul/ret, satır yorumu, "sonraki değişiklik", "incelemeyi gönder". Çizelge inceleme tabanı; yorumlar adım şeridine bağlansın.
5. **Diff okunabilirliği:** kelime bazlı vurgu, yinelenen blok tespiti, bağlamı göster aç/kapa, uzun satırda güvenli sarma; Sade'de `+N −M` ve tek satır özet, Kaput'ta tam diff.
6. **Sade/Kaput'u yoğunluk sözleşmesi yap ve çakışmayı çöz:** Sade = sonuç, kararlar, özet diff, onaylar; Kaput = tüm araç çağrıları, tam diff, telemetri, Harness ayrıntısı. Ya `Ctrl+K` mod anahtarı olsun, palet başka tuşa taşınsın ya da `DESIGN.md` güncellensin — ikisi aynı anda olamaz.
7. **Yakıt satırı:** `bağlam %42 · 84k/200k · $0.37 · kota 3g 14s`; tıklayınca segment kırılımı; sıkıştırma öncesi "Çizelge'ye yazıldı" uyarısı, sonrası "özetle değiştirildi" satırı.
8. **Adım şeridini durum makinesine çevir:** amaç + araç + süre + maliyet + durum + sonuç özeti; tıklayınca ilgili satıra atlar; bekleyen adım kehribar kama ile atar (azaltılmış harekette yalnız şekil).
9. **Harness rayı = karar günlüğü:** izin kontrolü, otomatik onay, sandbox reddi, model değişimi, sıkıştırma, MCP/eklenti çağrısı; "ne oldu + neden + hangi kural", "sadece kararlar" filtresi, dışa aktarma. Bu sektörde karşılığı olmayan ayrıştırıcı.
10. **Oturum kurtarma ve arşiv:** kalıcı kimlik, "diskteki transcript" yolu, Markdown/JSON dışa aktarma, arşiv (silme yerine), "kayıp transcript'leri tara" ekranı, sıkıştırma öncesi otomatik checkpoint.
11. **Composer:** çalışırken steer/kuyruk, `@` dosya, `/` komut, görsel yapıştırma, geçmiş (Ctrl+R); model/efor çipi tıklanınca yerinde seçici.
12. **Gezinme:** görünür girişler — Kaput, Çizelge, Terminal, Dosyalar için başlık çubuğunda "diğer görünümler" menüsü ya da palet içinde aksiyonlar; `?` ile tam kısayol haritası; `Ctrl+,` ayarlar.
13. **Erişilebilirlik:** düz metin ekran okuyucu modu, `aria-live` duyuruları (onay, hata, tamamlanma), renk + şekil + metin, azaltılmış hareket, 16 px ikonlarda aria-label.
14. **Boş durumlar ve onboarding:** her boş ekran sonraki adımı söylesin; ilk açılışta sağlayıcı + çalışma klasörü + güven onayı; Sade mod için üç adımlık 60 saniyelik tur.
15. **Plan ve MCP'yi aynı dille göster:** plan kalıcı belge ve onay kapısı; MCP/eklenti kartları mevcut sağlayıcı kartı dilinde (ad, durum, izin kapsamı, son çağrı, hata), tüm çağrılar Harness rayında.

## 5. Önerilen sıra

**Mevcut kararlara göre (Ocak ortası teslimi, `.memory/decisions/esitlik-tabani.md` + `OPEN.md`):**

1. **Jüri ekranı / gösterge paneli:** PR #13'ü birleştir (ray satırı + dört gösterge + soru kartı); Sade/Kaput anahtarı ve `Ctrl+K` çakışmasını çöz; adım şeridi; `DESIGN.md`'deki Katmanlar/Çıktılar sayfalarından teslime hangileri sığıyorsa; danışman ve görsel yapıştırma; `docs/gorseller` + `electron-gecis-plani` durum notu. Farkı gösteren: Harness rayı = karar günlüğü, Bağlam/Model/Tutar/Geri alma göstergeleri, Çizelge, A/B katman deneyi.
2. **Kabul testindeki eksikler:** `/plan` onay kapısı (`update_plan` yalnız araç); `/review` (temiz bağlamlı inceleyici); `/cost`/bağlam göstergesinin masaüstü karşılığı; inceleme yükseltmesi (hunk kabul/ret, satır yorumu, kelime diff'i, "Depoya işle"); en az `plan` ve `acceptEdits` izin kipleri (hem jüri hem günlük kullanım).
3. **Kabul ve sağlamlık:** gerçek modelle kabul denemeleri (Go kotasında), Tur 32 incelemesinden kalan P0/P1'ler, `eval` sonuçlarının rapora bağlanması.

**Teslimden sonra / ikinci dönem adayı (ayrı karar):** MCP istemcisi, plugin/özel komut, OS sandbox + sır maskeleme, ACP/IDE + LSP, agent view/worktree, bulut/web-mobil, i18n, auto-memory. Bu sıra pazarın taban çizgisini (§3) takip eder; 7 Aralık kapsam kararıyla çeliştiği için önce ürün sahibi kararı gerekir.

**İlk somut adım önerisi (bu oturumda başlanacaksa):** PR #13'ü birleştirip Sade/Kaput anahtarını tamamlamak ya da izin motoru + İzin Defteri. İkisi de diğer her şeyin güven zeminini kurar.

## Sınırlar ve doğrulanamayanlar

- **Proje hafızası:** `.memory` 28 Aralık'ta laptop'tan alındı (`~/Dev/coding_harness/.memory` → bu makinede `~/Dev/coding-agent-harness/.memory`, 46 not + git geçmişi, `master` @ `c9b6404`). Rapor notlarla çapraz kontrol edildi; `.memory` gitignore'lu olduğu için GitHub'a gönderilmedi. Daha eski notlarla çelişki olursa tarih ve `superseded_by` alanına bakılmalı.
- **Araştırma yöntemi:** altı ajan resmî doküman, sürüm notu, changelog ve bir kısmı forum/issue olmak üzere ~500 kaynak taradı; her biri kendi "doğrulanamayanlar" listesini tuttu. Ayrıntılı dosyalar `/home/hermes/.hermes/cache/scratch/arastirma-*.md` altındadır (bu depoda değil).
- **Sürüm kayması:** Claude Code 2.1.358 (24 Ara), Codex CLI 0.180.0 (23 Ara), OpenCode v2.6.7 (22 Ara), Crush v1.2.1 (24 Ara), Gemini CLI v0.74.1 (17 Ara), Qwen Code v0.33.1 (28 Ara), Zed 1.33.0, Cursor 3.x; 28 Ara itibarıyla daha yeni sürümler çıkmış olabilir.
- **Ürün değişimleri:** Roo Code 15 Mayıs 2026'da kapandı (Roomote'a geçti);[72] Continue Haziran 2026'da Cursor tarafından satın alındı ve durduruldu;[73] Cline 16 Aralık 2026'da Replit'e katılma duyurusu yaptı, açık kaynak istemciler sürüyor;[71] Aider Aralık 2026 itibarıyla hareketsiz (son sürüm 0.86.2, Şubat 2026);[74] Windsurf Cascade "legacy", ürün Devin Desktop'a dönüştü;[75] Cursor CLI, Grok Build TUI adıyla devam ediyor.[76] Bu ürünlere dair özellikler birincil dokümanlarından alındı; kurumsal/staging farkları değişebilir.
- **Doğrulanamayanlar:** Codex app sürüm bazlı bazı değişiklikler ikincil kaynak; OpenCode "100× hızlı" ve Qwen/Gemini fiyat-kota ifadeleri satıcı beyanı; Factory'nin 4.6x oturum metriği; Warp Agent Memory genel kullanılabilirliği; Cursor'ın 60 milyar dolarlık satın alma bedeli; Crush lisansı FSL-1.1-MIT (OSI açık kaynak değil, kaynak-erişilebilir). Forum/Reddit/HN alıntıları tek kullanıcı deneyimidir, genellenemez.
- **Openhood düzeltmeleri:** Araştırma brifindeki "checkpoint yok" varsayımı yanlış çıktı; görev başına checkpoint, `/undo` ve Çizelge mevcut. Öte yandan "custom slash komut" kısmen doğru (skill'ler `/ad` ile çağrılabiliyor). Bu raporda Openhood sütunu kod ve dokümanla düzeltilmiştir.
- **UI değerlendirmesi:** Ekran görüntüleri betikli modelle alınmış örneklerdir; gerçek modelle ve gerçek veriyle piksel bazlı değerlendirme sınırlıdır. Tasarım yargıları `DESIGN.md` ilkeleri, kod ve 28 Aralık 2026 ekran görüntülerine dayanır.

## Sources

[1] https://code.claude.com/docs/en/permission-modes
[2] https://code.claude.com/docs/en/checkpointing
[3] https://code.claude.com/docs/en/agent-view
[4] https://code.claude.com/docs/en/desktop
[5] https://code.claude.com/docs/en/mcp
[6] https://code.claude.com/docs/en/accessibility
[7] https://code.claude.com/docs/en/claude-code-on-the-web
[8] https://claude.com/resources/articles/claude-code-desktop-redesign
[9] https://learn.chatgpt.com/docs/agent-approvals-security
[10] https://learn.chatgpt.com/docs/sandboxing
[11] https://learn.chatgpt.com/docs/extend/mcp
[12] https://learn.chatgpt.com/docs/skills-and-plugins
[13] https://learn.chatgpt.com/docs/environments/git-worktrees
[14] https://learn.chatgpt.com/docs/code-review
[15] https://learn.chatgpt.com/docs/hooks
[16] https://learn.chatgpt.com/docs/cli/slash-commands
[17] https://learn.chatgpt.com/docs/cloud
[18] https://learn.chatgpt.com/docs/image-inputs
[19] https://learn.chatgpt.com/docs/app-server
[20] https://openai.com/index/introducing-the-codex-app
[21] https://opencode.ai/docs/mcp-servers
[22] https://opencode.ai/docs/permissions
[23] https://opencode.ai/docs/snapshots
[24] https://opencode.ai/changelog/v2.6.7
[25] https://opencode.ai/changelog/v2.6.0
[26] https://opencode.ai/docs/cli/keybinds
[27] https://crush.charm.land/getting-started
[28] https://crush.charm.land/configuration/permissions
[29] https://crush.charm.land/advanced/secret-redaction
[30] https://geminicli.com/docs/cli/plan-mode
[31] https://geminicli.com/docs/cli/checkpointing
[32] https://geminicli.com/docs/cli/sandbox
[33] https://geminicli.com/docs/reference/policy-engine
[34] https://qwenlm.github.io/qwen-code-docs/en/users/features/approval-mode
[35] https://qwenlm.github.io/qwen-code-docs/en/users/features/status-line
[36] https://qwenlm.github.io/qwen-code-docs/en/users/features/sandbox
[37] https://cursor.com/changelog/3-0
[38] https://ampcode.com/docs/threads
[39] https://docs.factory.com/autonomy-and-safety/sandbox
[40] https://docs.warp.dev/agents/local-agents/interactive-code-review
[41] https://docs.cline.bot/core-workflows/checkpoints
[42] https://docs.cline.bot/core-workflows/plan-and-act
[43] https://kilocode.ai/docs/customize/marketplace
[44] https://zed.dev/docs/ai/sandboxing
[45] https://zed.dev/docs/ai/agent-panel
[46] https://docs.github.com/en/copilot/concepts/customizations/lsp-servers
[47] https://kiro.dev/docs/ide/chat/autopilot
[48] https://factory.com/news/factory-desktop
[49] https://docs.devin.ai/desktop/devin-local/modes
[50] https://docs.warp.dev/agents/local-agents/interacting-with-agents
[51] https://github.com/anthropics/claude-code/issues/114986
[52] https://github.com/anthropics/claude-code/issues/118892
[53] https://forum.cursor.com/t/diff-iculty-seeing-whats-changing-agent-window/157588
[54] https://github.com/openai/codex/issues/41604
[55] https://github.com/LukasParke/tui-patterns
[56] https://opencode.ai/docs/cli/tui
[57] https://geminicli.com/docs/cli/rewind
[58] https://docs.cline.bot/mcp/mcp-overview
[59] https://kilocode.ai/docs/getting-started/settings/sandboxing
[60] https://ampcode.com/news/diffs
[61] https://docs.cline.bot/usage/acp
[62] https://opencode.ai/docs/cli/acp
[63] https://qwenlm.github.io/qwen-code-docs/en/users/features/multi-agent-coordination
[64] https://learn.chatgpt.com/docs/cli-customization
[65] https://code.claude.com/docs/en/tools-reference
[66] https://code.claude.com/docs/en/memory
[67] https://aider.chat/docs
[68] https://docs.warp.dev/agents/capabilities/planning
[69] https://kiro.dev/docs/specs
[70] https://docs.github.com/en/copilot/concepts/customizations/custom-agents
[71] https://docs.cline.bot/joining-replit
[72] https://raw.githubusercontent.com/RooCodeInc/Roo-Code-Docs/main/docs/sunset.md
[73] https://continue.dev
[74] https://pypi.org/project/aider-chat
[75] https://docs.devin.ai/desktop/cascade
[76] https://grok.com/news/cursor-is-now-grok-build
