# Openhood UI kalite araştırması — diğer harness'lar ne yapıyor, neyi yapamıyor

**Tarih:** 28 Aralık 2026 · **Kapsam:** masaüstü + TUI arayüz kalitesi · **Hedef:** `main` @ `f1d1b83`, PR #13, `.memory` notları

Bu rapor önceki rekabet raporunun **UI odaklı revizyonudur**. `.memory` notlarında ve önceki revizyonda konuşulan özellik boşlukları — izin motoru, MCP, plugin, OS sandbox, bulut, IDE/ACP, eşitlik tabanı — **kırpıldı**; onlar `.memory/decisions/` ve `.memory/tasks/OPEN.md`'de duruyor. Burada yalnız arayüz var: diğer harness'ların UI'ında ne var, ne yok/zayıf, Openhood bunun neresinde ve bizim UI'ımızın somut kusurları neler.

**Yöntem:** Altı paralel araştırma ajanı (Claude Code, Codex, açık kaynak TUI'ler, diğer ticari CLI'lar, editör gömülü ajanlar, UI/UX desenleri) resmî doküman, sürüm notu, changelog, TUI düzeni analizi, issue/forum ve inceleme yazılarını 28 Aralık 2026'da taradı; UI araştırması tek başına 83 kaynağa dayanıyor. Openhood tarafı bu oturumda kaynak kodu, `docs/tasarim/masaustu/DESIGN.md`, hedef taslak ve PR #13'ün yeni ekran görüntüleriyle denetlendi; vizyon filtresi `.memory` notlarından (`seffaf-harness-vizyonu.md`, `masaustu-arayuz-web.md`, `OPEN.md`) okundu. Dışarıdan gelen her iddia numaralı kaynak taşır; Openhood hakkındaki ifadeler kod/doküman doğrulamasıdır.

## 1. Kısa sonuç

- Pazar 2026'da **komuta merkezine** yakınsadı: oturum rayı, paralel ajan/worktree, kalıcı thread, oturum içi diff inceleme, izin profilleri. Fark artık "daha çok kart" değil, **karar anlarını görünür kılmak**: hangi ajan bekliyor, ne değişti, kabul mü ret mi, bağlam ne kadar doldu?
- **Masaüstünde en iyiler:** Claude Desktop (serbest paneller, side chat, üç ayrıntı seviyesi, agent view),[4][8][3] Codex (worktree, review pane, summary pane, Appshots),[20][13][14] Cursor Agents Window (tiled layout, tam ekran sekmeler, yoğunluk seçici — ama incelemesi zayıf).[37][84][85][86] **İncelemede en iyisi Warp** (dosya sidebar'ı + hunk + inline yorum + toplu gönder + refine)[40][91][92] ve **Kiro** (hunk başına Accept/Reject/Chat, "Approved for you").[47][95]
- **En iyi TUI'ler:** Claude Code (bilgi hiyerarşisi, onay diyalogları, klavye),[81][100] Codex CLI (native scrollback + politika önekli onay),[82] OpenCode (ret nedeni, diff_style, 30+ tema),[56] Crush (en okunaklı sidebar: bağlam, maliyet, LSP/MCP durumu),[27][28] Gemini CLI (rewind, 17 tema + otomatik tema),[31][57] Qwen Code (statusline presetleri, Agent Teams).[35][63]
- **Onların ortak açıkları bizim fırsatımız:** oturum kaybı (Claude, Codex, Cursor),[52][78][79][87] mod↔politika ayrışması (Claude Desktop, Warp),[77][93] gizli/yanıltıcı bağlam göstergesi (Warp %20 altında gizliyor, Cursor %78→%28 açıklamasız),[50][53] onay yorgunluğu, TUI'de kopyalama/scrollback, erişilebilirlik uçurumu.[55][51]
- **Openhood'un ayrıştırıcısı:** "Harness neye karıştı" rayı → **karar günlüğü** ("ne yaptı" değil "neye karışmadı/neyi neden onayladı"), Sade/Kaput **yoğunluk sözleşmesi**, Çizelge'nin **inceleme tabanı** olması, A/B katman deneyi, Türkçe üslup ve kendi görsel dili.
- **Bizim UI'da en somut açıklar:** `DESIGN.md` ile kod ayrışmış (Sade/Kaput anahtarı yok, `Ctrl+K` palete gitmiş, adım şeridi yok, Katmanlar/Çıktılar sayfası yok, parça inceleme/commit yok, görsel yapıştırma yok); **keşfedilebilirlik zayıf** (görünümlerin çoğu yalnız paletten açılıyor, jüri ekranı Kaput gizli); composer çalışırken kilitli (steer/kuyruk yok); oturum rayı yoksul; diff satır bazlı; `aria-live`/ekran okuyucu modu yok; ekran görüntüleri eski.

## 2. Değerlendirme ölçütleri

Bir ajan arayüzünün "kalitesi" iki zıt şeyin dengesidir: **yoğunluk** (her şey görünür, izlenebilir) ve **sakinlik** (kullanıcının dikkati karar anlarına kalır). Aşağıdaki 10 ölçüt bu dengeyi ayrıştırır:

1. **Hiyerarşi ve yoğunluk** — birincil eylem ve kritik durum ilk bakışta görünüyor mu; ayrıntı katlanabiliyor mu?
2. **Navigasyon ve keşfedilebilirlik** — tüm görünüm ve aksiyonlar görünür mü, palet/kısayol/`?` yardımı var mı?
3. **Tipografi** — okunan metin ile ölçülen değer ayrılmış mı; başlık kesmeleri, satır kırılmaları, ikincil kontrast?
4. **Renk ve kontrast** — renk tek başına anlam taşıyor mu; durum tonları tutarlı ve erişilebilir mi?
5. **Durum dili ve geri bildirim** — tek sözlük, tek yerde durum; boşta/bekliyor/çalışıyor/inceleme/bitti/hata ayrımı var mı?
6. **Karar anları** — onay, diff inceleme, plan onayı: niyet + etki + kapsam + ret nedeni görünüyor mu?
7. **Kurtarma** — oturum, değişiklik, geri alma, dışa aktarma, kayıp transcript tarama görünür mü?
8. **Klavye ve erişilebilirlik** — her şey klavyeden; ekran okuyucu düz metin modu, canlı bölge, azaltılmış hareket?
9. **Motion ve güven** — spinner'ın yerine anlamlı durum; sakin hareket; yanıltıcı animasyon yok.
10. **Tutarlılık** — aynı olgu aynı yerde aynı görünüyor mu; hedef tasarım ile kod aynı dili mi konuşuyor?

## 3. Masaüstü uygulamaları — ne var, ne yok

### Claude Code Desktop
- **Var/güçlü:** Claude Desktop içinde Code sekmesi; solda oturum rayı; sohbet, diff, tarayıcı, terminal, dosya panelleri **sürükle-bırakla** yerleştirilebiliyor; prompt altında ortam, klasör, model, izin modu seçicileri; `Cmd/Ctrl+;` **side chat**; Verbose/Normal/Summary; oturum kullanım düğmesi; `Cmd+/` kısayol listesi; proje/PR ile otomatik arşiv.[4][8]
- **Yok/zayıf:** Aynı üründe mod ile politika ayrışabiliyor (Auto'da terminal pane'i onay istiyor, effort sessizce düşüyor);[77] oturumlar uyarısız kaybolabiliyor, sidebar'da başlık kalıp transcript silinebiliyor;[52][78] onay/politika bildirimleri ekran okuyucuya ulaşmıyor.[51]
- **Ders:** Serbest panel + side chat + üç ayrıntı seviyesi "komuta merkezi"nin en olgun örneği; ama izin/politika tek görünür gerçek olmalı.

### OpenAI Codex (ChatGPT masaüstü içinde Codex sekmesi)
- **Var/güçlü:** Proje bazlı thread'ler, worktree, local/cloud, **review pane** (Unstaged/Staged/Commit/Branch/Last turn; satır yorumu; hunk stage/revert), summary pane (plan/kaynak/artifact), uygulama içi tarayıcıda sayfaya yorum, PR inceleme, `⌘K` komut menüsü, tema/font kişiselleştirme, Appshots, pop-out/pin.[20][14][103][102]
- **Yok/zayıf:** Bağımsız inceleme "işlevsel ama rafine değil" diyor: sıkışık panel aralıkları, kod ile sistem mesajını ayırmayan tipografi, tutarsız kısayollar, sıkıcı dosya navigasyonu;[80] app thread geçmişi CLI'da sağlamken kaybolabiliyor;[79] sıkıştırma kullanıcıya açıklanmıyor.
- **Ders:** İnceleme + worktree + summary pane aynı pencerede; tipografi/boşluk disiplini bizim elimizdeki en ucuz fark.

### Cursor — Agents Window
- **Var/güçlü:** Ajan merkezli yeni arayüz; ajanlar sekmelerde/ızgara **tiled layout**; tam ekran sekme; kompakt sohbette araç yoğunluğu Compact/Balanced/Detailed; Design Mode (tarayıcıda öğe seç, yorum yaz); diff'ten dosyaya atlama; boş durumda branch seçimi.[37][84][85][86]
- **Yok/zayıf:** İnceleme yalnız `git diff` (çalışma ağacı vs HEAD); tur bazlı kabul/ret yok;[53][88] diff balonlarını tek tek açmak, sabit Review paneli, undock/fullscreen ve "Next Change" yok;[86][89] kelime bazlı diff isteniyor;[88] geçmiş güncelleme sonrası sidebar'da kayboluyor, transcript diskte ama indekslenmiyor;[87] "Review" listesi tüm geçmişi karıştırıyor.[89]
- **Ders:** "Ajan filosu" düzeni güzel; inceleme derinliği olmayınca gösterge paneli yarım kalıyor.

### Warp
- **Var/güçlü:** Terminal + ajan aynı pencerede; Code Review paneli sağda, dosya sidebar'ı + hunk; `↑/↓` hunk, `←/→` dosya, `Enter` kabul, `R` refine, `E` düzenle; **Interactive Code Review**: satıra yorum, yorumları toplayıp tek seferde ajana gönder; ajan çalışırken prompt kuyruğa alınabiliyor; bağlam göstergesi %20 üstünde + "View breakdown" (sistem prompt/tool tanımı/konuşma/son girdi/görseller); otomatik özetleme.[40][91][92][50]
- **Yok/zayıf:** Diff inceleme Git dizini ister;[40] gösterge %20 altında görünmez, model değişince bir sonraki mesajda güncellenir;[50] `Agent decides` pratikte `Always ask` gibi, denylist allowlist'i eziyor, kullanıcı neden onay istendiğini anlamıyor;[93] tema/marka terminal alışkanlığına bağımlı.
- **Ders:** İnceleme akışının en olgun hali; hunk + toplu yorum + refine kavram olarak alınmalı.

### Kiro
- **Var/güçlü:** IDE içi chat; workflow seçici (Spec, Plan, Bug Fix, Quick Spec); spec'ler `requirements.md / design.md / tasks.md` olarak yaşıyor; Markdown Review'da pasaj bazlı yorum; Supervised modda her dosya değişikliğinde hunk başına **Accept / Reject / Chat inline**; "Approve for me" modunda modelin onayladığı her aksiyon **"Approved for you"** etiketiyle görünüyor; reviewer bulguları önem derecesiyle ve Fix/Accept/Respond ile.[95][69][47] Reviewer'ın 50 dosya / 8.000 satır / 200 KB diff sınırı var.[104]
- **Yok/zayıf:** IDE'ye bağlı; küçük işler için spec akışı ağır; workflow+mod sayısı çok.[95][69]
- **Ders:** "Approved for you" + hunk içi Chat + kalıcı plan artifact'ı — üçü de bizim dilimize çevrilebilir.

### OpenCode Desktop
- **Var/güçlü:** Oturumlar sekme veya sidebar; her satıra diff yorumu; yerleşik tarayıcı yan yana; sekme ayrı pencereye çekilebiliyor; kapatılan pencere "Undo" toast'ı; **ekran okuyucu modu (Auto/On/Off), 63 dil**; netleştirilmiş izin istemleri (MCP argüman özeti, hedef, görünürlük, otomasyon kapsamı); Markdown/JSON export; `Ctrl+Tab`, `Ctrl+O` son oturumlar, `Ctrl+P` palet.[96][97][24][56]
- **Yok/zayıf:** Son aylarda çok hızlı yeniden düzenlendi (Electron→Rust, sekmeler/sidebar varsayılanları); plugin SDK deneysel; çoklu panel/sekme modeli yeni kullanıcıya karmaşık gelebilir; mesaj gönderince otomatik en alta kayma ve alternate screen'de kopyalama şikâyeti.[97][56]
- **Ders:** Erişilebilirlik ve i18n ciddiye alınınca ürün "herkes için" oluyor; biz en azından ekran okuyucu düz metin modunu almalıyız.

### Factory Droid
- **Var/güçlü:** Native masaüstü; solda oturum sidebar'ı; oturumun yanında doküman, sunum, PDF, canlı web sitesi, tam kod diff önizlemesi; **Design mode**: canlı önizlemede öğe seçip noktaya yorum; satır bazlı diff yorumu; Droid Computers (bulut veya kendi makinesi); mobil; sohbette Mermaid/grafik/tablo/dashboard üretimi.[48][94]
- **Yok/zayıf:** Çok sayıda yüzey (sohbet, preview, terminal, browser, doküman, makine, mobil) tek üründe; enterprise kurulum/makine yönetimi ağır; bağımsız UX verisi sınırlı; "4.6x oturum" satıcı metriği.
- **Ders:** "Noktaya yorum" terminal dışı kullanıcıya kapı açıyor; bizim için görsel yapıştırma + önizleme yorumu uzun vade.

### Devin Desktop / Devin Local (eski Windsurf Cascade)
- **Var/güçlü:** Başlangıç sayfası ajan girdisine odaklı; son oturumlar/projeler + önerilen görevler + "Open project / Clone repository / Connect via SSH"; mod seçici girdinin altında (Code/Smart/Ask/Plan/Bypass); Plan modu repo dışında **kalıcı Markdown plan dosyası** üretir, "Implement" ile Code'a geçer; `@` menüsünden plan dosyası yeni oturuma taşınır.[90][49]
- **Yok/zayıf:** Rebrand + "Cascade legacy" kafa karışıklığı; Smart mod onay almadan karar verip kotaya yazıyor; kota bitince her aksiyon yeniden sormaya dönüyor; aynı üründe mod + onay modeli + sandbox üst üste biniyor.[49][75]
- **Ders:** Boş durumda "önerilen görev + son oturum + proje" üçlüsü ilk değeri hızlandırıyor; plan dosyasının oturumlar arası yaşaması güçlü fikir.

### Zed — Agent Panel + Threads Sidebar
- **Var/güçlü:** Editör içinde Agent Panel; Threads Sidebar proje bazlı; satırda başlık, durum, çalışan ajan; terminal thread'leri aynı listede; `Cmd+Alt+J` sidebar, `Ctrl+Tab` hızlı değiştirici, `Cmd+G` thread geçmişi; arşiv/geri yükleme + worktree otomatik geri getirme; "Copy as Markdown / Open Thread as Markdown"; mesajı düzenleyip yeniden gönderme; kuyruktaki mesajı **Steer** ile araya sokma; ACP ile dış ajanlar; regex tabanlı `always_allow/always_deny/always_confirm`.[45][99]
- **Yok/zayıf:** Özellikler dış ajana göre değişiyor (thread restore, token kullanımı); editör merkezli yapı masaüstü "gösterge paneli" arayan kullanıcıya dar; her ajan için thread geçmişi/aktarım yok.
- **Ders:** Kuyruk + Steer + "Open Thread as Markdown" ucuz, yüksek değerli desenler; bizim composer'da eksik.

### Amp
- **Var/güçlü:** Thread işin birimi; her thread'in URL'si web/CLI/masaüstü/mobil aynı thread'i açıyor; sidebar son 72 saat + pinlenenler; Running/Waiting/Snoozed/Inactive/Archived bölümleri; yanıt solda, sağda **Changes** paneli (Ship/Review/Sync); diff algoritması yinelenen blokları ayıklıyor; bölüm bazlı yorum + etkileşimli stage; `Ctrl+O` palet.[38][60][83]
- **Yok/zayıf:** CLI bilinçli olarak izin sorularını, temaları ve sidebar'ı kaldırdı; bağlam göstergesi yok, otomatik sıkıştırma ~%90'da; TUI'de metin seçimi/kopyalama, büyük thread'de gecikme/scroll şikâyeti.[83][98]
- **Ders:** "Her şeyi kaldırma" felsefesi yeni kullanıcıyı zorluyor; Openhood sadeleştirmeyi kaldırarak değil, Sade'de özetleyip Kaput'ta açarak yapmalı.

### Kısa kenar notları
- **Kilo Code:** Agent Manager'da diff paneli + worktree, avatar yığınıyla Running/Done/Error/Needs input, kalkan düğmesiyle runtime auto-approve, "Revert to here/Redo", marketplace.[43][111][112]
- **Cline:** Plan/Act toggle, kategori bazlı Auto Approve, chat içinde checkpoint satırı + Compare/Restore, TUI durum satırında model/bağlam/maliyet/git diff, Kanban'da worktree'li kartlar.[41][42][113]
- **GitHub Copilot:** VS Code Chat view + Agents window (sessions/automations/customizations + Changes/Browser); working set'te Keep/Undo, istek bazlı Restore Checkpoint; `/plan`, `#todos`; CLI'da sidebar + Sessions tab, `/context` bileşen dökümü, `Esc Esc` rewind.[102]

## 4. TUI'ler — ne var, ne yok

Kurulu ortak anatomi: transcript + altta composer + footer + overlay'ler.[55] Fark iskeletin içini doldurma biçiminde.

### Claude Code (TUI)
- **Düzen:** Tek sütun; kullanıcı, asistan ve araç çağrıları `⏺/●` ile; araç sonuçları `⎿` altında ve katlanmış; üstte spinner + `esc to interrupt` + süre + token; altta görev listesi, çerçeveli composer ve footer. Fullscreen modda composer sabit, transcript yalnız görüneni render eder.[81]
- **Güçlü:** Bilgi hiyerarşisi + klavye akışı; onay diyaloğu akışın içinde, düzenlemede renkli diff, bash'te "explain this command"; `Yes / Yes, don't ask again for … / No`, `Tab` ile yorum, `Shift+Tab` mod döngüsü; `Ctrl+T` todo, `Ctrl+O` transkript, `Ctrl+R` geçmiş, `Ctrl+G` editör, `Esc Esc` rewind; `/` komut, `@` dosya, `!` shell; özel `statusLine` betiği; 6 tema + daltonize + Auto.[81][100][6]
- **Yok/zayıf:** Tek sütun diff incelemeyi terminalde daraltıyor; çok uzun satırlar sarmalanmadan kesiliyor; native scrollback/flicker tartışması; ekran okuyucu modu var ama onay istemlerinin görsel kaldığı hata raporu.[55][51]

### OpenAI Codex CLI
- **Düzen:** Hibrit: tamamlanan geçmiş terminalin **native scrollback**'ine ekleniyor, yalnız alt panel (composer, durum, footer) yeniden çiziliyor; araç çağrıları exec/diff hücresi; onaylar alt panelde modal.[82]
- **Güçlü:** Native scrollback + kopyalama; diff hücresinde başlık `Edited path (+N -M)`, satır numarası, `+/-`, `⋮`, syntax highlighting; onayda **"Yes, and don't ask again for this command in this session"** ve "commands that start with …" politika öneki; ret her zaman "No, and tell Codex what to do differently"; `/resume` transkript önizlemeli; `Esc Esc` önceki mesaja dönüp fork; `/keymap`, `/permissions`, `/statusline` alan seçimi, footer `% context left`.[82][16][64]
- **Yok/zayıf:** Terminal escape'leri tmux/Windows Terminal'de kırılgan; çok büyük diff'te binlerce satır basıp sohbeti yukarı itiyor; kullanıcı özet + isteğe bağlı açma istiyor.[54][55]

### OpenCode (TUI)
- **Düzen:** Full-screen alternate buffer; solda transcript, sağda sabit 42 sütun sidebar (dar ekranda drawer); composer en altta; izin/soru istemleri ikisinin arasında.[56][107]
- **Güçlü:** **Ret nedeni yazma alanı** (model geri bildirim alıyor); **Allow once / Allow always / Reject**; 30+ JSON tema + `system`; `diff_style` (auto/stacked/split); sidebar'da todo, token/bağlam %, değişen dosyalar, LSP/MCP durumu; sekmeler (`Ctrl+Tab`), `Ctrl+O` son oturumlar, `Ctrl+X` leader, `Shift+Tab` agent, `F2` model; ekran okuyucu modu + 63 dil; `/undo`/`/redo`.[56][24][26]
- **Yok/zayıf:** Mesaj gönderince otomatik en alta kayma; alternate screen'de kopyalama/scrollbar davranışı; v2'de LSP devre dışı; tema/klavye ayar sayısı yeni kullanıcıyı boğabilir.[56][24]

### Crush
- **Düzen:** Full-screen; solda sohbet, sağda sabit 32 sütun sidebar; altta tek satır kısayol yardımı; composer üstünde "N Todos / N Queued" pill'leri.[27][108]
- **Güçlü:** **En okunaklı sidebar:** cwd, model/sağlayıcı/düşünme seviyesi, bağlam % + oturum maliyeti, değişen dosyalar (+/−), LSP/MCP durum noktaları; onayda **yan yana gerçek diff** + fullscreen; Allow / Allow for session / Deny; `Ctrl+T` todo, `Ctrl+P` palet, `Ctrl+G` yardım; `crush serve` ile çoklu TUI aynı oturuma; tema seçici + canlı önizleme.[27][28][106]
- **Yok/zayıf:** 32 sütun transcript'i daraltıyor; alternate screen kopyalama/scrollback'i zorlaştırıyor; compact modda sidebar kayboluyor; `crush run` düz metin, JSON yok.

### Gemini CLI
- **Düzen:** Varsayılan inline scrollback; header'da logo/sürüm, `Ink <Static>` ile transcript bir kez scrollback'e yazılıyor; altta spinner, todo tray, kuyruk, toast, çerçeveli composer, footer.[31]
- **Güçlü:** TodoTray composer üstünde + `Ctrl+T`; **ExitPlanModeDialog** ile plan onayı, `Ctrl+X` planı editörde aç; `Esc Esc` **rewind** (sohbeti geri al / kodu geri al / ikisi), `/resume` aramada zaman + ilk mesaj + tur; 17 tema + `ui.autoThemeSwitching`[105] (terminal arka planını 60 sn'de bir kontrol edip açık/koyuya geçer); onayda "Allow for this file in all future sessions" / "No, suggest changes"; footer öğeleri yapılandırılabilir (cwd, branch, sandbox, model, bağlam %, kota, bellek, oturum, token, satırlar); `Ctrl+B` arka plan shell, `Ctrl+O` mesaj genişletme; policy engine.[31][30][33][57]
- **Yok/zayıf:** Varsayılan `hideContextPercentage=true` (bağlam yüzdesi gizli); flicker/scrollback bug geçmişi; ekran okuyucu ayrı ağaç; tmux/SSH sürtünmesi.[31][55]

### Qwen Code (kısa)
- **Güçlü:** Beş onay modu + sınıflandırıcı; **`/statusline` preset/komut**; **Agent Teams/Arena** ve koordinasyon araçları; bwrap/Landlock sandbox; `/goal`, `/diff`, `/vim`, `/theme`.[34][35][63]
- **Zayıf:** Gemini CLI çatalından gelen buton/terminoloji mirası; dokümanlarda sürüm/1.0 paritesi belirsiz.

### TUI'lerin ortak açık problemleri
Native scrollback ile flicker'sız akış arasında denge yok; tmux/SSH en kötü desteklenen ortam; transcript kopyalama UI chrome'uyla kirleniyor; uygulama içi arama nadir; `Shift+Enter` terminale göre değişiyor; ekran okuyucu iki uçta (özel ağaç ya da hiç).[55][110] Openhood TUI'si bu sorunları "çözdüm" diye değil, **kaçış kapaklarıyla** (transcript dump, `$EDITOR`, copy-on-select, exit breadcrumb, `--raw`) tasarlamalı — mevcut `/copy`, `/export`, sade akış ve tema çeşitliliği bu yönde iyi bir başlangıç.

## 5. Desen matrisi — kimde var, kimde yok, bizde ne var

| Desen | En iyi örnek | Zayıf/eksik örnek | Openhood bugün (kod) | Hedef |
|---|---|---|---|---|
| Komuta merkezi / durum panosu | Claude agent view[3], Cursor tiled[37], Codex[20] | Sekmeler "hangi iş?" sorusunu cevaplamıyor; Claude/Codex/Cursor'da oturum kaybı[52][79][87] | Ray + Ana sayfa 5 sayaç; durum zenginliği az | Ray = pano: durum + son eylem + süre + branch + dosya + maliyet |
| Durum sözlüğü | OpenCode "üretiyor / bitti-ama-incelemedin / bitti-ve-inceledin"[24] | "İçeriksiz spinner" gözlemlenebilirlik değil[55] | `running/waiting/idle`; "İnceleme" ve "Hata" ayrımı yok; farklı yerlerde farklı sözcük | Tek sözlük: Bekliyor/Çalışıyor/İnceleme/Bitti/Hata |
| Mod görünürlüğü | Kiro "Approved for you"[47] | Claude Desktop mod↔politika ayrışması[77]; Warp denylist sürprizi[93] | Ayarlar'da iki kip; başlıkta sürekli rozet yok | Üstte mod + kaynak; otomatik onay etiketi |
| Kapsamlı onay | Codex politika öneki[16], Gemini kalıcı dosya izni[33], OpenCode ret nedeni[56] | "Always allow" nereye yazıldı belirsiz[77] | İzin kartı + E/O/R; kapsam seçimi, ret nedeni, "neden soruyor" yok | Niyet + etki + kapsam + ret notu |
| Hunk inceleme + yorum | Warp[40], Kiro[47], Codex review pane[14] | Cursor yalnız git diff, "Next Change" yok[86][88] | Dosya bazlı kabul/red; hunk/yorum yok | Bu adım / tüm oturum + hunk + satır yorumu |
| Diff okunabilirliği | Amp yinelenen blok ayıklama[60]; Cursor kelime diff talebi[88] | Uzun/nesir satırlarda satır bazlı renk yetersiz | Satır bazlı renk + `+/-`, satır sarma var; kelime vurgusu, hunk ayracı, katlama yok | Kelime bazlı vurgu + bağlamı göster + özet/aç |
| İnceleme tabanı | Warp breakdown[50]; Reado "önce oku, sonra yorumla"[114][115] | Review listesi geçmişi karıştırıyor[89] | Çizelge checkpoint var; "son incelemenden beri" yok | Çizelge = inceleme tabanı; okundu işareti |
| Bağlam/maliyet/kota | Crush sidebar[27], Warp breakdown[50], Codex `/statusline`[64] | Warp %20 altında gizli[50]; Cursor %78→%28 açıklamasız[53] | Titlebar `Meter` (bağlam %, token, tutar, limit) — iyi | Yakıt satırı her zaman görünür; sıkıştırma öncesi checkpoint uyarısı |
| Plan artifact | Kiro spec trio[69], Devin kalıcı plan dosyası[49], Gemini ExitPlanMode[30] | Plan chat içinde kaybolur | `update_plan` satırı; plan modu/onay kapısı yok | Plan çizelgesi + "Uygula" ile Code'a geç |
| Adım şeridi | Claude spinner+süre+kesme[81], Factory görselleştirme[48] | İçeriksiz spinner; gecikmeli durum | Yok (PR #13 de getirmiyor) | Amaç+araç+süre+maliyet+durum; tıkla → satıra atla |
| Oturum kurtarma/arşiv | Zed thread geçmişi[45], Amp URL'li thread[38], OpenCode export[97] | Claude/Codex/Cursor "transcript diskte, UI'de yok"[52][79][87] | JSONL, `/resume`, Çizelge restore; arşiv/export/scan yok | Kalıcı kimlik + export + arşiv + "kayıp tara" |
| Palet + @ + ! + ? | OpenCode `Ctrl+P`[56], Claude `/ @ !`[100], Zed[45] | İki ayrı sistem (slash+palet), keşfedilemeyen kısayol[55] | `Ctrl+K` palet; 2 aksiyon; `@`, `/`, `?` yok | Tek palet + aksiyonlar + kısayol haritası |
| Klavye/Vim/keymap | Codex `/keymap` `/vim`[64], Zed klavye-öncelikli[45] | Cursor temel kısayol eksikleri[86] | Yok (TUI `/help` var) | `?`, `Ctrl+,`, Vim opsiyonu |
| Tema + a11y | OpenCode 63 dil + ekran okuyucu[24][97], Claude düz metin modu[6] | Claude onay istemleri görsel, okuyucuya ulaşmıyor[51] | Tek hood teması (koyu/açık), focus-visible, aria-label; `aria-live`, ekran okuyucu modu yok | Düz metin modu + canlı bölge + kapsamlı aria |
| Bildirim/dikkat | Claude bildirimleri[6], OpenCode attention[56] | Her şey bildirim olursa gürültü | Bitti + izin bekliyor, odakta sessiz | 4 durum + sessiz saatler + tıkla→adıma git |
| Paralel ajan/worktree | Cursor tiled[84], Codex worktree[13], Zed parallel[99] | Worktree/bağlam çakışması kullanıcıyı kaybettirir | Katman + crew API'si; UI'de worktree etiketi/ızgara yok | Ray'de branch/worktree + Kaput'ta ızgara |
| Side chat / fork / kuyruk-steer | Claude side chat[4], Zed Steer[45], Codex `Esc Esc` fork[82] | — | Composer çalışırken kilitli; fork/steer yok | Çalışırken kuyruk/steer + side chat |
| Görsel/önizleme yorumu | Cursor Design Mode[37], Factory noktaya yorum[48] | Yalnız web/UI; bakım yükü | Görsel yapıştırma yok (CLI `-i` var) | Görsel + dosya yorumu aynı katmanda |
| Onboarding/boş durum | Devin başlangıç[90], Kiro workflow[95] | Logo-only boş ekran, çok mod | Empty state'ler + ilk bağlantı diyaloğu var; 60 sn tur yok | 3 örnek görev + tur + güven onayı |

## 6. Openhood UI'su: güçlü yönler ve somut sorunlar

### 6.1 Güçlü yönler (korunmalı)

- **Kendi kimliği:** gösterge paneli metaforu, Martian Mono + Instrument Sans, dik köşe, kılcal çizgi, kehribar kama, kendi 16 px simge takımı, üç ses (nötr model, kehribar harness, mavi kullanıcı). `brand.css` renk sabitlerini `themes.py` değişkenlerine bağlıyor, `color-mix` ile türetiyor; tema testleri ≥4.5:1 kontrast denetliyor.
- **Türkçe üslup disiplini:** kullanıcıya görünen tüm metin `copy.py`'de, `T()`/`L()` bekçi testleriyle TSX'te Türkçe harf/renk sabiti yasak; fiil-önce satırlar, tek sözlük.
- **Özgün kavramlar:** "Harness neye karıştı" rayı, Sade/Kaput iki kipi, Çizelge (görev başına snapshot + geri yükleme), Katman Karşılaştırması (A/B), sağlayıcı kartları, komut paleti, oturum rayı grupları, boş durum bileşeni (`Empty`), odak halkası (`:focus-visible`), bildirim izni aç/kapa.
- **Teknik tasarım olgunluğu:** 3 sütunlu kabuk `1700px` ve `980px` kırılımlarında daralıyor; iki panelli görünüm 1000px altında tek panele düşüyor; `prefers-reduced-motion` lamba, nokta, spinner ve akış adımını kapatıyor; DiffView satırları sarmalıyor (`pre-wrap` + `overflow-wrap`), kopyalamayı engellemiyor; `Empty` bileşeni tüm boş görünümlerde kullanılıyor.

### 6.2 Sorunlar (kod + ekran görüntüsü taraması)

**A. Hedef tasarım ile sapma (DESIGN.md §5, §8, §9)**
1. **Sade/Kaput anahtarı yok.** `DESIGN.md` `Ctrl+K`'yi Sade ↔ Kaput açık geçişine veriyor; kodda `Ctrl+K` komut paletini açıyor (`App.tsx:113`). `DESKTOP_TERM_MODE_SADE/HOOD` metinleri `copy.py`'de var ama hiçbir bileşen kullanmıyor. İki kip ayrı "görünüm" değil, bir **yoğunluk sözleşmesi** olmalı.
2. **Adım şeridi yok.** Hedef tasarımın Kaput açık ekranındaki adım şeridi (amaç, araç, süre, maliyet, durum) main'de ve PR #13'te yok.
3. **Ray satırının yerinde açılması + dört gösterge** (Bağlam/Model/Tutar/Geri alma) yalnız PR #13'te; main'de ray satırı tıklanamaz bir `<li>`, altta tek `Meter`.
4. **Katmanlar ve Çıktılar sayfaları yok.** `DESIGN.md` §9 Katmanlar'da seçili katman paneli + Wilson aralığı + deneme başlatma, Çıktılar'da görev çıktıları tanımlıyor; kodda Ayarlar içinde yalnız katman checkbox'ları var, çıktılar sayfası hiç yok.
5. **İnceleme yüzeysel.** `ChangesView.tsx` dosya başına Kalsın/Geri al + "tümünü kabul et" + yenile + sor; parça (hunk) kabul/ret, satır yorumu, parça açıklaması, **"Depoya işle"** yok. Kabul etmek yalnız değişikliği listeden gizliyor.
6. **Ayarlar'da danışman yok.** `core/advisor.advise` çekirdekte var; Ayarlar yalnız Model, Efor, Görünüm (koyu/açık), Katmanlar, İzinler (sabit metin), Bağlantılar'dan ibaret. "Danışman önerisi / elenenler / uygula" bloğu yok; izin kategorisi statik yazı.
7. **Görsel yapıştırma yok** (CLI'da `-i` var); Dosyalar/Terminal/Hafıza salt okunur; otomatik güncelleme yok.

**B. Gezinme ve keşfedilebilirlik**
8. `TitleBar.tsx` yalnız iki sekme basıyor: **Çalışma** ve **İnceleme**. Terminal, Dosyalar, Çizelge, Kaput, Karşılaştırma yalnız `Ctrl+K` paletinden ya da sağ üstteki böl diyaloğundan açılıyor; görünür giriş yok. **Kaput açık jüri ekranı olarak tasarlandığı halde menüde yok** — sunumda paletten `Kaput` yazmak gerekiyor.
9. Komut paleti yalnız 2 aksiyon (Yeni görev, Bağlantı ekle) + sayfalar + görünümler + oturumlar içeriyor; model/efor değiştirme, açık/koyu, katman aç/kapa, izin, `/` komutları gibi aksiyonlar yok. `Ctrl+,` ayarlar kısayolu yok; `?` kısayol haritası yok.
10. Rail'de yalnız çalışma klasörü plakası, Yeni görev, Görevler, oturumlar, Ayarlar var; **Hafıza, Özelleştirme, Çalışma klasörleri sayfaları yalnız paletten** erişilebiliyor.

**C. Oturum rayı ve durum dili**
11. Oturum satırı durum noktası + başlık + değişen dosya sayısından ibaret; **son eylem, süre, branch/worktree, maliyet yok**. `sidebar.py` grupları `pinned / running / waiting / idle / recent`; "İnceleme bekliyor" ve "Hata" durumu yok, `STATE_ORDER` çalışanı en üste alıyor (kullanıcı girdisi bekleyen ikinci sırada).
12. Aynı durum farklı yerlerde farklı sözcüklerle: ray grup etiketi, başlıktaki `DESKTOP_TAB_STATE` etiketi, tooltip'ler; tek sözlük ve tek görünür yer yok.
13. Oturum arşivi, dışa aktarma (masaüstünde), "kayıp transcript tara" yok; silme/arşiv ayrımı yok.

**D. Composer ve akış**
14. **Çalışırken composer kilitleniyor:** `WorkView.tsx` `disabled={locked || (session.running && !asking)}`. TUI'de araya girme varken masaüstünde **steer/kuyruk yok**; uzun görevde kullanıcı yalnız bekleyebiliyor.
15. Composer'da `@` dosya önerisi, `/` komut menüsü, geçmiş oku (Ctrl+R), görsel yapıştırma yok; tek çip model adı ve tıklayınca Ayarlar'a gidiyor (yerinde seçici yok). Gönder butonu `disabled` durumda soluk görünüyor, "ne zaman aktif" ipucu yok (ekran görüntüsünde belirsiz).
16. Soru kartı: `1 Türkçe / 2 İngilizce` seçili/hover durumu aynı gri tonla görünüyor; "Enter ile seç" ipucu yok (ekran görüntüsü incelemesi).

**E. İnceleme ve diff**
17. `DiffView.tsx` yalnız satır bazlı renk + `+`/`−` + satır numarası gösteriyor; **kelime bazlı vurgu, hunk ayracı, "bağlamı göster" katlama, "tüm dosya / sadece diff" yok**. Satırlar sarılıyor (iyi) ama uzun nesir satırlarında hangi kelimenin değiştiği görünmüyor.
18. "Bu adım / tüm oturum" ve "son incelemeden beri" ayrımı yok; Çizelge yalnız görev başına geri yükleme yapıyor, incelendi işareti/yorum tabanı yok.
19. `TimelineView` geri yükleme diyalogla çalışıyor (iyi) ama "sohbeti geri al / kodu geri al / ikisi" seçenekleri yok; yalnız dosya geri yükleme.

**F. Yoğunluk, okunabilirlik, durum**
20. Uzun başlıklar hem ray satırında, hem başlık çubuğunda, hem soru kartı başlığında üç noktayla kesiliyor; `title` ipucu var ama dar kolonlarda bağlam kaybı sürüyor. Çalışma klasörü kartındaki Windows yolu kelime ortasından kırılıyor (`openhood-örn / master`).
21. PR #13 ekran görüntüsünde **aynı `Döngü koruması` uyarısı** sohbette üç satır + sağ rayda üç satır olarak tekrarlanıyor; merkez ile ray aynı olguyu iki kez gösteriyor, görsel gürültü. Öneri: sohbette tek satır "art arda 5 kez tekrarlandı → ayrıntı", ray satırı açıldığında olay listesi.
22. İkincil etiketler (`ÇALIŞMA KLASÖRÜ`, `SENDEN BEKLİYOR`, model/düşünme satırı) düşük parlaklıkta; `MODEL: 1` gibi metriklerin ne saydığı bağlamsız. "TUTAR: yok" boş değerinin "henüz hesaplanmadı" mı "0" mı olduğu belirsiz.
23. Sol raydaki aktif görev ikonu ile merkezdeki durum rozeti farklı simgeler kullanıyor; aynı olgu için iki görsel dil.

**G. Erişilebilirlik, klavye, bildirim**
24. `aria-live` hiç yok; onay bekliyor / tamamlandı / hata / "sana ihtiyaç var" ekran okuyucuya canlı duyurulmuyor. Düz metin ekran okuyucu modu yok.
25. `:focus-visible` ve bazı `aria-label`'lar var (iyi); ikon-only butonların tamamının aria-label'ı olduğu doğrulanmadı. `?` yardım haritası, `Ctrl+,`, Vim opsiyonu yok.
26. Bildirim yalnız iki olayda (`finished`, `waiting`) ve pencere odaktaysa sessiz (iyi); "inceleme hazır", "hata", sessiz saatler yok; tıklayınca ilgili adıma değil oturuma gidiyor.

**H. Boş durumlar, onboarding, dokümantasyon**
27. Empty state metinleri var (`Henüz görev yok`, `Çizelge boş`, `Harness henüz araya girmedi`); ilk açılışta sağlayıcı yoksa bağlantı diyaloğu var. Ancak Sade mod için 60 saniyelik tur, güven/çalışma klasörü onayı ve her boş ekranda "sonraki adım" yönlendirmesi (ör. Değişiklikler'de "henüz değişiklik yok → görev başlat") sınırlı.
28. `docs/gorseller/masaustu-*.png` eski mor, yuvarlak köşeli arayüzü gösteriyor; yeni hood ekran görüntüleri yalnız `feat/masaustu-gostergeler` dalında (PR #13). `docs/electron-gecis-plani.md` başlığı "Aşama 0 bitti, devam kararı bekliyor" diyor; aynı belge Aşama 1–6'nın bittiğini yazıyor.

**I. Teknoloji/performans notu**
29. Electron + React + FastAPI sidecar sağlam ve ekibin bildiği yol; ancak OpenCode masaüstünü Rust/Rune'a taşıyıp "100× hızlı, %40 küçük" iddia ediyor.[25] Kısa vadede sorun değil; demo sonrası web istemcisi + native kabuk seçeneği açık tutulmalı. (Mevcut paket ~150 MB ve `npm run dist` Windows'ta ~128 MB.)

## 7. Öncelikli UI iş listesi

Kapsam: yalnız arayüz kalitesi; özellik kararları (MCP, izin motoru vb.) `.memory`'de. Sıra teslim (Ocak ortası) gözetilerek.

### Teslim öncesi — jüri ekranı ve hedef tasarım (P0)

1. **PR #13'ü birleştir**, sonra **Sade/Kaput anahtarını** `DESIGN.md`'ye göre çalıştır: `Ctrl+K` mod anahtarı, palet `Ctrl+P` (ya da `DESIGN.md`'de kararı netleştir). Açık/koyu ve kip tercihi oturum boyunca korunsun; adım başına "ayrıntıyı aç".
2. **Kaput açık kipi** = jüri ekranı: adım şeridi (amaç, araç, süre, maliyet, durum), bağlam penceresi, model rolleri, maliyet/kota, geri alma noktaları. Ana ekrandan **görünür** bir girişle ulaşılsın (palete gizlenmesin).
3. **Ray = durum panosu + karar günlüğü:** durumlar `Bekliyor / Çalışıyor / İnceleme / Bitti / Hata`; satırda son eylem + süre + branch/worktree + dosya sayısı + maliyet; "Bekliyor" en üstte. Ray satırı açıldığında "ne oldu / neden / hangi kural" + "sadece kararlar" filtresi. `loop_guard` tekrarını sohbette tek satıra indir.
4. **Değişiklikler'i inceleme yüzeyi yap:** "Bu adım / Tüm oturum" + "son incelemeden beri"; hunk kabul/ret, satır yorumu, kelime bazlı diff, "tüm dosya / sadece diff", "incelemeyi gönder", **"Depoya işle"**. Çizelge'yi inceleme tabanı + "sohbeti/kodu geri al" seçenekleriyle tamamla.
5. **Görünür gezinme:** başlık çubuğunda "diğer görünümler" menüsü ya da rail'de Kaput/Çizelge/Terminal/Dosyalar girişleri; palette aksiyonlar (açık/koyu, katmanlar, model/efor, yeni görev, bağlantı); `?` kısayol haritası; `Ctrl+,` Ayarlar. Hafıza/Özelleştirme/Projeler görünür olsun.
6. **Composer:** çalışırken mesaj yazıp kuyruğa alma / araya girme; `@` dosya, `/` komut, geçmiş (Ctrl+R), görsel yapıştırma; gönder butonunun aktif/devre dışı durumu ve "Enter ile seç" ipuçları; soru kartında seçili/hover farkı.
7. **Durum ve okunabilirlik:** başlık kesmelerine tooltip + gerektiğinde iki satır; dar kolonda path kırılması yerine orta kesme; ikincil etiketlerde kontrast tabanı; "MODEL" gibi metriklerde sayının anlamı (ör. "1 model" yerine "ana: luna"); "TUTAR" boş değerini "henüz yok" olarak açıkla; aynı olgu için tek simge dili.
8. **Erişilebilirlik:** `aria-live` duyuruları (onay, hata, tamamlanma, "sana ihtiyaç var"), **ekran okuyucu düz metin modu**, tüm ikon butonlarda aria-label, odak sırası; `prefers-reduced-motion` kapsamını tüm animasyonlara yay.
9. **Boş durum + onboarding:** her boş görünüm sonraki adımı söylesin; Sade için 3 adımlık 60 saniyelik tur; ilk açılışta sağlayıcı + çalışma klasörü + güven onayı.
10. **Doküman ve ekran görüntüsü:** `docs/gorseller` yeni tasarımla yenilensin; `electron-gecis-plani.md` durum notu düzeltilsin; `DESIGN.md` ↔ kod arasındaki `Ctrl+K` çelişkisi tek karara bağlansın.

### Teslim sonrası (UI)

11. Sade/Kaput yoğunluk sözleşmesini tamamla (Sade = kararlar/özet diff; Kaput = tam diff/telemetri).
12. Oturum kurtarma: kalıcı kimlik, Markdown/JSON export, arşiv/geri yükleme, "kayıp transcript tara".
13. Kaput'ta oturum ızgarası (satır = oturum; sütun = durum/branch/dosya/maliyet/son eylem) + A/B denemeyi burada yan yana göster.
14. Side chat / fork / kuyruk-steer; "mesajı düzenleyip yeniden gönder".
15. Diff deneyimi: kelime vurgusu, yinelenen blok, "bağlamı göster", satır yorumlarının kod değişince yeniden çapalanması.
16. Görsel/önizleme yorumu (Design mode benzeri) — görsel yapıştırma altyapısıyla birlikte.
17. Platform hedefli erişilebilirlik denetimi (ekran okuyucu + yüksek kontrast + tam klavye).

### Yapılmaması gerekenler
- Claude'un 60 araçlık setini veya Codex'in 90+ plugin panelini kopyalamak (bağlam ve bakım maliyeti).
- Kart yığını eklemek; Sade/Kaput'u ikiden fazla yoğunluğa bölmek.
- Bağlam/maliyet göstergesini gizlemek ya da eşik altında kaldırmak.
- Tek tema, dik köşe, kehribar kama ve Türkçe üslup kararlarını bozmak.
- "Ekran okuyucu modu"nu ikinci sınıf ayrı bir ekran gibi tasarlamak; aynı verinin düz metin görünümü olmalı.

## Sınırlar ve doğrulanamayanlar

- **Proje hafızası:** `.memory` 28 Aralık'ta laptop'tan alındı (`~/Dev/coding_harness/.memory` → `~/Dev/coding-agent-harness/.memory`, 46 not + git geçmişi, `master` @ `c9b6404`). Bu rapor notlarla çapraz kontrol edildi; `.memory` gitignore'lu olduğu için GitHub'a gönderilmedi.
- **Araştırma yöntemi:** Altı ajan resmî doküman, sürüm notu, changelog, TUI analizi ve bir kısmı forum/issue olmak üzere ~500 kaynak taradı. Ayrıntılı dosyalar `/home/hermes/.hermes/cache/scratch/arastirma-*.md` altındadır. Ekran görüntüsü sayfalarının bir kısmı Cloudflare/JS nedeniyle açılamadı; düzen tarifleri resmî doküman/alt metin ve changelog açıklamalarına dayanır.
- **Sürüm kayması:** Claude Code 2.1.358 (24 Ara), Codex CLI 0.180.0 (23 Ara), OpenCode v2.6.7 (22 Ara), Crush v1.2.1 (24 Ara), Gemini CLI v0.74.1 (17 Ara), Qwen Code v0.33.1 (28 Ara), Zed 1.33.0, Cursor 3.x; 28 Ara itibarıyla daha yeni sürümler çıkmış olabilir.
- **Ürün değişimleri:** Roo Code 15 Mayıs 2026'da kapandı (Roomote'a geçti);[72] Continue Haziran 2026'da Cursor tarafından satın alındı ve durduruldu;[73] Cline 16 Aralık 2026'da Replit'e katılma duyurusu yaptı, açık kaynak istemciler sürüyor;[71] Aider Aralık 2026 itibarıyla hareketsiz (son sürüm 0.86.2, Şubat 2026);[74] Windsurf Cascade "legacy", ürün Devin Desktop'a dönüştü;[75] Cursor CLI, Grok Build TUI adıyla devam ediyor.[76]
- **Doğrulanamayanlar:** Codex app sürüm bazlı bazı değişiklikler ikincil kaynak; OpenCode "100× hızlı" ve Qwen/Gemini fiyat-kota ifadeleri satıcı beyanı; Factory'nin "4.6x oturum" metriği; Warp Agent Memory genel kullanılabilirliği; Cursor'ın 60 milyar dolarlık satın alma bedeli; Crush lisansı FSL-1.1-MIT (OSI açık kaynak değil, kaynak-erişilebilir). Forum/Reddit/HN alıntıları tek kullanıcı deneyimidir, genellenemez.
- **UI değerlendirmesi:** Openhood tarafı `main` + PR #13 kodu ve iki yeni ekran görüntüsüyle sınırlı; gerçek modelle canlı kullanım, ekran okuyucuyla oturum ve performans ölçümü yapılmadı. Hedef taslak `docs/tasarim/masaustu/index.html` ile kod arasındaki fark, "hedef" değil "kod" ölçütüyle değerlendirildi.

## Sources

[3] https://code.claude.com/docs/en/agent-view
[4] https://code.claude.com/docs/en/desktop
[6] https://code.claude.com/docs/en/accessibility
[8] https://claude.com/resources/articles/claude-code-desktop-redesign
[13] https://learn.chatgpt.com/docs/environments/git-worktrees
[14] https://learn.chatgpt.com/docs/code-review
[16] https://learn.chatgpt.com/docs/cli/slash-commands
[20] https://openai.com/index/introducing-the-codex-app
[24] https://opencode.ai/changelog/v2.6.7
[25] https://opencode.ai/changelog/v2.6.0
[26] https://opencode.ai/docs/cli/keybinds
[27] https://crush.charm.land/getting-started
[28] https://crush.charm.land/configuration/permissions
[30] https://geminicli.com/docs/cli/plan-mode
[31] https://geminicli.com/docs/cli/checkpointing
[33] https://geminicli.com/docs/reference/policy-engine
[34] https://qwenlm.github.io/qwen-code-docs/en/users/features/approval-mode
[35] https://qwenlm.github.io/qwen-code-docs/en/users/features/status-line
[37] https://cursor.com/changelog/3-0
[38] https://ampcode.com/docs/threads
[40] https://docs.warp.dev/agents/local-agents/interactive-code-review
[41] https://docs.cline.bot/core-workflows/checkpoints
[42] https://docs.cline.bot/core-workflows/plan-and-act
[43] https://kilocode.ai/docs/customize/marketplace
[45] https://zed.dev/docs/ai/agent-panel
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
[60] https://ampcode.com/news/diffs
[63] https://qwenlm.github.io/qwen-code-docs/en/users/features/multi-agent-coordination
[64] https://learn.chatgpt.com/docs/cli-customization
[69] https://kiro.dev/docs/specs
[71] https://docs.cline.bot/joining-replit
[72] https://raw.githubusercontent.com/RooCodeInc/Roo-Code-Docs/main/docs/sunset.md
[73] https://continue.dev
[74] https://pypi.org/project/aider-chat
[75] https://docs.devin.ai/desktop/cascade
[76] https://grok.com/news/cursor-is-now-grok-build
[77] https://zenn.dev/mohhh_ok/articles/2026-12-claude-code-desktop-known-issues?locale=en
[78] https://github.com/anthropics/claude-code/issues/61952
[79] https://github.com/openai/codex/issues/17354
[80] https://wetheflywheel.com/en/guides/codex-desktop-app-review
[81] https://github.com/LukasParke/tui-patterns/blob/main/claude-code/index.md
[82] https://github.com/LukasParke/tui-patterns/blob/main/codex-cli/index.md
[83] https://github.com/LukasParke/tui-patterns/blob/main/amp/index.md
[84] https://cursor.com/changelog/3-1
[85] https://cursor.com/changelog/3-4
[86] https://forum.cursor.com/t/cursor-3-0-agentic-ide-huge-potential-but-blocked-by-key-usability-gaps/156803
[87] https://forum.cursor.com/t/missing-chat-history-in-agents-window/159795
[88] https://forum.cursor.com/t/agent-diff-review-show-character-level-word-level-changes-not-just-changed-lines/155776
[89] https://forum.cursor.com/t/can-we-remove-this-review-panel-in-the-agent-make-it-opt-in-at-least/147619
[90] https://docs.devin.ai/desktop/getting-started
[91] https://docs.warp.dev/agents/local-agents/code-diffs
[92] https://docs.warp.dev/code/code-review
[93] https://docs.warp.dev/agents/capabilities/agent-profiles-permissions
[94] https://docs.factory.com/factory-app/overview
[95] https://kiro.dev/docs/ide/chat
[96] https://opencode.ai/desktop
[97] https://opencode.ai/changelog
[98] https://www.reddit.com/r/AmpCode/comments/1n7zz89/amp_cli_is_now_a_full_tui_lets_take_a_tour
[99] https://zed.dev/docs/ai/parallel-agents
[100] https://code.claude.com/docs/en/interactive-mode
[102] https://help.openai.com/en/articles/11369540-use-the-codex-app-for-enabling-multiple-codex-agents-in-parallel
[103] https://openai.com/index/codex-for-almost-everything
[104] https://kiro.dev/changelog/ide/introducing-kiro-reviewer-preview
[105] https://geminicli.com/docs/cli/themes
[106] https://crush.charm.land/configuration/themes
[107] https://github.com/LukasParke/tui-patterns/blob/main/opencode/index.md
[108] https://github.com/LukasParke/tui-patterns/blob/main/crush/index.md
[110] https://github.com/LukasParke/tui-patterns/blob/main/analysis/index.md
[111] https://kilocode.ai/docs/automate/agent-manager
[112] https://kilocode.ai/docs/code-with-ai/platforms/vscode
[113] https://docs.cline.bot/usage/tui
[114] https://dev.to/urion/my-agent-writes-the-code-now-i-built-an-ide-for-the-part-thats-left-reading-it-1k03
[115] https://www.cssdesignawards.com/sites/reado/50254
