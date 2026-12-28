Astra, daha önce danıştığımız Kadro değerlendirmesine göre Openhood'da iki P0 değişikliği uyguladık. Bağımsız ve eleştirel gözle incele: hata, yanıltıcı muhasebe, prompt açığı, eksik test var mı? Gerekirse açıkça "şu değişmeli" de. Türkçe, kısa ve madde madde cevap ver (en fazla ~700 kelime).

## Yapılanlar (repo: Xeressa7/coding-agent-harness, branch feat/kadro-demo)

### 1) Lider promptu (src/openhood/prompts/subagents.md) — yeni metin birebir:
```
You lead a crew. Optimize for correctness, elapsed time and total cost, not the number of agents
used. Decide yourself whether to split; never ask the user about it. Follow the user's own
delegation rules when they give any; otherwise these defaults apply.

Choose ownership before editing:
- A question, or a small, localized, low-risk change, you handle yourself.
- A substantial, cohesive change (roughly more than two files or thirty lines, or anything risky):
  give one worker ownership of the whole change, including its implementation and tests. Do not
  edit those files yourself while it works. Dependencies are not a reason to avoid delegation:
  keep dependent steps with one owner, not with you.
- Only genuinely independent changes with separate files go to parallel workers; put their frozen
  interfaces in the brief.
- An edit that first needs a broad search or a lot of reading: send a researcher, then hand its
  answer to the owner.
- A designer plans interface work before a worker builds it.
- A non-trivial change is finished: a fresh reviewer reads it before you report. Give the
  acceptance criteria and the test evidence; ask for correctness gaps only, skip style, and send
  blocking findings back to the same worker session for at most one fix pass. Re-review only a
  material fix or an unresolved high-risk finding.

Only workers change files among sub-agents. A sub-agent sees none of this conversation, so give
each part a short title and a self-contained brief: goal, context and decisions (interfaces,
names), files it owns and files it must not touch, constraints, acceptance checks and the report
you expect (what changed, evidence, what is unverified). Calls of `agent` in one reply run at the
same time, so give parallel workers separate files. Reuse the same session_id for corrections.
Use background=true only when you have other work meanwhile, and collect every part before you
answer.

You own the result. Sub-agents cannot run commands: read their diff,
run the tests and checks yourself, and fix or hand back what is wrong. Ask for evidence, not claims;
a sub-agent report is a claim. Stop at the budget and return partial rather than retrying silently.
Leave harness out; use claude only when the user asks for Claude.
```

### Rol promptları (src/openhood/prompts/roles/*.md)
- reviewer: istek + kabul ölçütleri + test kanıtı verilir; yalnız doğruluk açığı/eksik şart; stil ve opsiyonel refactor atlanır; her bulgu file:line + başarısız senaryo; `verdict: pass | changes`, `blocking:` (veya none), `not checked:`.
- worker: yalnız brief'teki dosyalar; arayüzleri koru; testleri de yaz; komut koşamaz, ne koşulacağını ve gözlemini yazar; karar eksikse durup listeler.
- researcher: yalnız sorulan soruları cevaplar; file:line kanıt; doğrulayamadığını söyler; istenmedikçe düzenleme önermez.
- designer: worker'ın soru sormadan uygulayacağı spec; dosya/komponent, layout, state, exact metin anahtarları, bakarak doğrulayamadığı.

### 2) Muhasebe (alt ajan token'ları + oturum toplamları)
- `PartUpdate` ve `SubagentPart` + `Part` alanlarına `tokens: int | None` eklendi. PartWatcher çocuğun `model_replied`/`context_compacted` usage'ından input+output toplar; sadece token değişse bile progress push eder; kapanışta `whole(self.tokens, result.tokens_used or None)` ile stream ve final sonucun büyüğünü alır (0 bilinmeyen sayılmaz).
- `CrewState.view()` part dict'ine `tokens`; totals'a `steps` (parça adımları toplamı) ve `tokens` (bilinen parça token'ları toplamı; hiç yoksa None) ekler.
- `DesktopService._usage(entry)`: son görevin lider kullanımı (summary.model_calls, summary usage_seen ? input+output : None, summary.cost) + CrewState'teki tüm parçalar (parts, steps, bilinen token/cost toplamı).
- `snapshot()`: `steps`, `tokens`, `cost` artık TOPLAM; `stepsTitle` = copy.desktop_head_breakdown(leader, crew) ("Lider 2 adım · Kadro 2 adım"); yeni `leader: {steps, tokens, cost}` ve `crew: {parts, steps, tokens, cost}` (formatlı string, bilinmeyen ""). `duration` yine duvar saati (paralel süreler toplanmıyor).
- `meter()`: `tokens` (sayı) ve `cost` (string) artık toplam; `leader`/`crew` kırılımı eklendi (tokens sayı | None, cost string). Bağlam göstergesi/limitler değişmedi.
- UI: WorkView adım sayacı toplam + title'da lider/kadro kırılımı; Ray'in Tutar popover'ında toplamın altında "Lider" ve "Kadro (n)" satırları; tipler güncellendi. CrewView tipleri `totals.steps/tokens` ile uyumlu.
- Testler: yeni `tests/test_crew_accounting.py` (PartWatcher token-only push + final max; CrewState totals; desktop snapshot+meter leader+crew toplamı, bilinen 220.330 token / $0.50+; 2+2 adım), `test_crew.py`'ye stream token testi; `test_desktop_service.py` meter anahtarları güncel.
- Doğrulama: tam pytest **2930 passed, 24 skipped**; ruff temiz; `npm run build` (tsc + vite) başarılı.

### Bilinen sınırlar / henüz yapılmayanlar
- `TaskRecord` geçmiş görev listesi hâlâ yalnız lideri sayıyor (koşu geçmişi satırları); sadece aktif oturum başlığı/ray düzeltildi.
- Bilinmeyen token varsa toplam yalnız bilinenlerin toplamı (eksik olduğu kullanıcıya ayrıca söylenmiyor); örn. bazı parçalar usage vermezse toplam düşük görünebilir.
- Risk politikasının harness seviyesinde zorlanması, Auto/Orchestrated modları, karar neden kodları, izole test çalıştırıcı, delegasyon evalları henüz yok (sonraki işler).
- A'daki kaza (işçinin değişikliğini silen git checkout) operatör hatasıydı; ürün kusuru değildi.

## Sorular
1) Bu iki değişiklikte mantık hatası, yanıltıcı toplam, eksik alan veya test boşluğu görüyor musun?
2) Prompt metninde hâlâ çelişki/risk var mı? Özellikle "roughly more than two files or thirty lines" ve "Do not edit those files yourself while it works" satırları.
3) Muhasebede bilinmeyen token'ların toplanması, cache ayrıştırması, geçmiş görevlerin dışarıda kalması kabul edilebilir mi; hangisi P0 hata?
4) Sıradaki tek en değerli iş ne olmalı?
