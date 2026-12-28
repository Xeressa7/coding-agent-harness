Sen kıdemli bir AI ürün mimarısın; bir kodlama ajanı harness'ı olan Openhood'un alt ajan (Kadro) mekaniği hakkında bağımsız ve eleştirel bir değerlendirme yapmanı istiyoruz. Taraflı olma; verilerin sınırlarını belirt, bizim yorumlarımızın neresi zayıf/yanlışsa söyle.

## 1. Ürün ve mevcut mimari
Openhood bir kodlama ajanı harness'ı (Python CLI + masaüstü arayüzü). "Kadro" özelliği: model advise ile lider + worker/researcher/designer/reviewer rollerine farklı modeller atanır (kullanıcı onaylar); lider `agent` aracıyla rol kısıtlı alt ajan açar. Alt ajanlar:
- ebeveyn konuşmasını görmez (yalnız kendi rol prompt'u + liderin brief'i);
- worker dışındakiler dosya yazamaz; hiçbiri komut çalıştıramaz;
- alt ajan alt ajan açamaz (derinlik 1);
- aynı yanıttaki `agent` çağrıları paralel çalışır; arka plan + `agent_output`/`agent_stop` ve `session_id` ile devam var;
- rol başına model/efor, bütçe/kota/fallback yönetimi var (rakiplerden güçlü taraflarımız).

Mevcut lider talimatı `src/openhood/prompts/subagents.md` (birebir):
> You lead a crew: `agent` hands one part of the task to a sub-agent with a role. Decide yourself whether to split and do it at once; never ask the user about it. Split when:
> - the task has independent changes in different files: one worker for each;
> - an edit first needs a broad search or a lot of reading: a researcher, then you edit with its answer;
> - a non-trivial change is finished: a reviewer reads it before you report.
> A designer plans interface work before a worker builds it. Do the task alone when it is a question, a small or single-file change, or steps that depend on each other: a hand-over costs more than it saves.
> A sub-agent sees none of this conversation: give each part a short title and a prompt that stands on its own, with the goal, the files, the constraints and what to report. Calls of `agent` in one reply run at the same time, so give parallel workers separate files. Use background=true only when you have other work meanwhile, and collect every part before you answer.
> You own the result. Only workers change files, and none of them can run commands: read their diff, run the tests and checks yourself, and fix or hand back what is wrong. Leave harness out; use claude only when the user asks for Claude.

Rol promptları kısa: researcher (oku/ara, dosya değiştirme, kısa cevap), worker (yalnız gereken dosyalarda değişiklik yap, komut koşamaz, ne değiştiğini raporla), reviewer (başka ajanın işini incele, değişiklik yapma, sorunları ciddilik sırasıyla file:line ver), designer (arayüz tasarımı, dosya değiştirme yok).

Kullanıcının kalıcı kuralları (ilgili kısım): ana oturum (Hermes'te lider) uygulama kodu/testi yazdırır; iş alt ajana brifle verilir; istisna küçük iş (yeri belli, en çok 2 dosya ve ~30 satır, riskli değil). Ayrıca riskli iş (para, güvenlik, veri izolasyonu, geri alınamaz yazma) ayrı bir güçlü alt ajana yazdırılır, ayrı güçlü model inceler.

## 2. Gözlemlediğimiz sorun (gerçek koşular, n=1 — kontrollü deney değil)
Gerçek proje: Go CLI (agent-context), görev: "iki oturum aynı anda kapanınca hafıza kayıtları birbirine giriyor; kapanışlar sırayla yazılsın, farklı oturumların kayıtları ayrı kalsın, yarım dosya kalmasın; testlerle doğrula."

- **Koşu A (kullanıcı cümlesinde 'kadronu kullan: araştırmacı baksın, işçi düzeltsin, denetçi kontrol etsin' eklendi):** Lider 6 parça açtı: araştırmacı → işçi → denetçi → işçi (bulgular) → işçi (kaza sonrası geri koyma) → denetçi (son onay). 14:48, toplam 147 adım, 6,07M toplam token, ~$1,23 (lider $0,59; iki denetim turu $0,57; işçi 3,14M token'a rağmen $0,04). Testler geçti; 8 dosya +656/−13. İki denetim turu da gerçek bulgular getirdi (stale süresi/kilit kapsamı; sonra Windows hataları).
- **Koşu B (aynı görev, 'kadronu kullan' cümlesi yok, aynı kadro/model):** Lider kodu kendisi yazdı, testleri kendisi koşturdu; yalnızca son denetim için 1 parça açtı (denetçi, glm-5.3, 10 adım, 1 dk 44 sn, $0,21). 6:44, toplam 65 adım, 2,68M token, $1,14. Testler geçti; 9 dosya +534/−8. Denetçi Windows'ta 2 hata buldu, lider düzeltti; ikinci bağımsız denetim yok.
- **Muhasebe:** Oturum başlığındaki token/adım/maliyet yalnız lideri sayıyor; alt ajanlar dahil toplam kadro görünümünde ($0,59 vs $1,23). Bu yüzden ekranda temiz koşu "daha çok token/adım" gibi görünüyor (lider 1,49M vs 2,37M), oysa toplam tersi (6,07M vs 2,68M; 147 vs 65 adım).
- Model dağıtımı: öneri çalıştı (beş rol, yedekler), ancak temiz koşuda lider araştırmacı/işçi çağırmadı; Kadro vaadi "farklı modelleri etkin kullanmak" ise bu bir beklenti açığı, "gerektiğinde kullanabilmek" ise normal olabilir.

## 3. Bizim hipotezlerimiz (lütfen zayıf olanları söyle)
H1: `subagents.md` içinde çelişki var: satır 5 "a researcher, then you edit" lideri kendi düzenlemesine yönlendiriyor; satır 18 "Only workers change files" ise sadece işçilerin değiştirdiğini söylüyor. "otherwise do it alone" varsayılanı da baskın → lider kendi yapıyor.
H2: Brief yazma maliyeti + senkron bekleme + alt ajanın komut koşamaması, liderin kendi yapmasını cazip kılıyor.
H3: Bu görev bağımlı adımlar zinciri (close/handoff/flush/index aynı düzeltmenin parçaları); ürünün kendi kuralı "bağımlı adımlar → tek başına" diyor. Yani temiz koşudaki solo davranış yanlış olmayabilir; 6 parçalı koşu gerçek paralellik değil, sıralı devir zinciriydi ve daha pahalı/uzundu.
H4: Reviewer tek başına en yüksek getirili parça; ama iki tur ve pahalı model maliyeti %46'ya çıkardı.
H5: Muhasebe/UI hatası maliyet kararlarını çarpıtıyor.
H6: Model ailesine göre delegasyon eğilimi değişiyor (Claude/Codex/OpenCode promptlarında model bazlı "spawn etme" kuralları var).

## 4. Açık kaynak haritaları (özet; kaynak kod/prompttan çıkarıldı)
- **Claude Code:** Agent tool; taze izole bağlam varsayılan; fork modu tüm konuşma + parent prompt cache'ini paylaşır; arka plan varsayılan; Explore/Plan salt-okuma; tools/disallowedTools, model/effort, permissionMode, worktree isolation, maxTurns, maxBudgetUsd; derinlik 3, eşzamanlılık 64/32; rapor tarama/güvenilmeyen içerik işareti; /usage alt ajan dökümü. Prompt varyantlarında "delege etmeyi kullanıcı istemediyse yapma"ya kadar değişen talimatlar var.
- **Codex CLI (açık kaynak):** V1/V2 çok-ajanlı; spawn_agent/send_message/followup_task/wait_agent; V2 varsayılan `fork_turns=all` (tüm geçmiş), ortak workspace, 4 thread (root dahil); rol TOML ile model/instructions; worktree yok; review alt ajanı ayrı ve salt-okuma.
- **OpenCode:** `subagent` her zaman arka plan; taze bağlam + proje talimatları/skills; `sessionID` resume; derinlik 2; GPT promptlarında bazı sürümlerde "kullanıcı açıklıkça istemedikçe spawn etme" kuralı; Kod Modu JSON şema + Promise.all ile fan-out.
- **Crush:** tek `task` ajanı; çocuk yalnız brief+env; 350 adım + araçsız wrap-up; hata sınıfları; pruning `agent` raporlarını korur; TUI dispatch/headless bloklayan.
- **Gemini CLI:** `invoke_agent`; system prompt eşiği: >3 dosya / yüksek hacimli çıktı / spekülatif araştırma → delege; 1–2 turluk cerrahi iş → kendin; izole bağlam; zorunlu complete_task; yazma araçlı paralel ajan yasak; alt ajan politika motorunda adıyla görünür; delegasyon davranış evalları (should/should NOT delegate) var.
- **Qwen Code:** `Agent`; varsayılan arka plan + <task-notification> (status/result/usage); fork tüm konuşma + cache; send_message resume; eşzamanlılık 10, derinlik 5; brief rehberi talep üzerine skill (≈586 token/istek tasarrufu); Don't peek/race/relaunch kuralları.
- **OpenHands V1:** `task` (bloklayan, sadece final yanıt), `workflow` map_agents (paralel, default 8), child_conversation (worktree); koordinatör: "Leave the investigation to the worker. If you are reading code to write a brief, the worker should be reading it."; "worker fails twice → aynı brifi tekrar verme"; max_iteration/max_budget; fail-closed izin; STATIC/DYNAMIC prompt + 240-event condenser.
- **SWE-agent:** delegasyon yok; RetryAgent/Reviewer/Chooser ayrı model; context pruning, call limit, blocklist.
- **Cline/Roo/Kilo:** Cline serbest spawn_agent + configured subagents + Agent Teams (max 2 eşzamanlı); Roo orchestrator modu + sıralı new_task, paralel yok (geri alınmış); Kilo task_id resume, derinlik 1, deny tavanı.
- **Goose:** delegate/load; roster 160 karakter açıklama + "when to call"; çocuk minimal sistem promptu; şema doğrulamalı final_output; eşzamanlılık 5; alt ajan alt ajan açamaz.
- **Aider:** subagent yok; architect/editor iki model; editor boş geçmiş + repo map'siz; repo map bütçesi clamp(max/8,1024,4096), özet clamp(max/16,1024,8192); cache-sıralı prompt.

## 5. Çapraz kanıt (kaynaklardan)
- Anthropic multi-agent research: +%90,2 (araştırma), ~15× chat token; "kodlama işlerinin çoğunda araştırmadaki kadar paralelleşebilir parça yok".
- Google "Towards a Science of Scaling Agent Systems" (180 konfig): paralelleşebilir görevde +%80,9; sıralı görevde −%39…−%70; bağımsız paralel ajanlar hata amplifikasyonu 17,2× vs merkezî 4,4×.
- MAST (1642 trace): hataların ~%44 tasarım/şart, ~%32 ajanlar arası uyumsuzluk, ~%23,5 doğrulama; nesnel doğrulama müdahalesi +%15,6.
- AgentCARD: heterojen roller +%44 doğruluk veya 12× düşük maliyet; yanlış rol-model −%36.
- Harness Effect: sadece orkestrasyon değişikliği kalite eşdeğerlikte maliyet −%41, token −%38, süre −%44; delegasyon yalnız en güçlü 2 modelde güvenilir.
- Cost of Consensus: homojen tartışma 2,1–3,4× token, doğruluk eşit/düşük.
- BenchAgent: 6 multi-agent workflow'un 5'i tek kontrole yenik, 4,34×'e kadar token.
- Randomness: SWE-bench Verified tek koşu sapması 2,2–6,0 puan.

## 6. Sana sorularımız
1) Bu tabloyu ve hipotezleri nasıl değerlendiriyorsun? Hangi çıkarımlarımız abartılı/eksik/yanlış?
2) Openhood'un liderine nasıl bir delegasyon kuralı koymalıyız? "Lider takdir etsin" mi, ölçülebilir eşik mi (>2 dosya/~30 satır veya riskli → worker; geniş arama → researcher; bitmiş iş → reviewer gibi)? `subagents.md`'deki çelişkiyi nasıl düzeltirsin? Lider kendi de düzenleyebiliyorken "Only workers change files" ne demeli?
3) Bu görev tipi (bütüncül hata) için doğru topoloji ne? Reviewer tek tur mu, iki tur mu? Reviewer farklı/pahalı model mi olmalı? Alt ajanlara komut koşma izni verilmeli mi (test için)?
4) Muhasebe/UI için ne yapmalıyız? Oturum toplamı alt ajanları nasıl içermeli? Hangi metrikler ölçülmeli?
5) Öncelik sıramız ne olmalı: P0/P1/P2? Neyi yapmamalıyız? Hangi değişiklikleri test/evals ile kilitlemeliyiz?
6) Bize katılmadığın noktaları açıkça söyle; özellikle "kadro" özelliğinin vaadi, maliyeti ve model-per-role yaklaşımı hakkında dürüst ol.

Türkçe, net ve madde madde cevap ver; gerekirse örnek prompt metni ver. Kısa tutma; en fazla ~1.200 kelime.
