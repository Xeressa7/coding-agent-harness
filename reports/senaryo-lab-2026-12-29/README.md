# Senaryo laboratuvarı — 2026-12-29

Bu rapor `feat/senaryo-lab` üzerindeki deterministik senaryo laboratuvarının gerçek koşum
çıktısıdır. **Seçimler lab referansıdır**: ürün seçicisi değildir ve canlı LLM model tavsiyesi
değildir. Üretim `crew_proposal`/`advisor` karar davranışı değiştirilmedi (yalnız sağlayıcı adına
özel iki koşul plan tablosunun türüne bağlandı); sahte sağlayıcılar üretim UI'ına
ve gerçek `PROVIDERS` kaydına kalıcı olarak eklenmez, yalnız `world()` kapsamında overlay edilir.

## Nasıl çalıştırılır

```bash
uv run openhood scenario list
uv run openhood scenario list --json
uv run openhood scenario run plus-opencode-go-cold
uv run openhood scenario run plus-opencode-go-cold --json
uv run openhood scenario run                 # tüm senaryoların özet tablosu
uv run pytest -q tests/test_scenario_lab.py  # hızlı, ağsız, LLM'siz
```

Lab bileşenleri:

- `src/openhood/scenario/schema.py` — TOML/veri modeli, doğrulama, `now` sabitleme, gerçek
  sağlayıcı id'lerini yasaklama.
- `src/openhood/scenario/world.py` — `PROVIDERS`, `plan_table`, `plans.ALLOWANCE_USD`,
  `plans.WINDOW_FRACTION`, `roles.PROFILES`, `live_plans` ve `pricing.META` snapshot/restore;
  `persist_to(None)`; dosya/ağ/home yazımı yok.
- `src/openhood/scenario/build.py` — senaryoyu gerçek `plan_table.PlanTable`, `live_plans`
  girdileri, `ModelInfo`, `Candidate` (`advisor.candidate_rows`), `LimitWindow`, `CapabilityFacts`
  ve `crew_proposal.listing` çağrısına derler.
- `src/openhood/scenario/evaluate.py` — yalnız lab referansı için deterministik sıralama; cevap
  gerçek `crew_proposal.check`'ten geçirilir; JSON + Markdown/table raporu.
- `src/openhood/scenario/cli.py` + `cli/app.py` — `openhood scenario list|run`.
- `src/openhood/scenario/data/` — `models.toml`, `providers.toml`, `scenarios/*.toml`.
- `core/crew_proposal.py` — sağlayıcı adı özel durumları (`PLAN_PROVIDERS`, `provider ==
  "chatgpt"`) plan tablosunun `kind == "subscription"` ve "allowance'sız subscription" anlamına
  çevrildi; gerçek davranış korunur.

## Varsayımlar ve sentetik işaretler

- **Tüm model skorları ve fiyat/limit profilleri illüstratif/sentetiktir**; doğrulanmış üçüncü
  taraf ölçümü değildir. `models.toml` başlığında ve her `CapabilityFacts.sources` alanında
  `synthetic-scenario`, Terminal-Bench etiketinde `(lab)` / `synthetic-lab` işareti vardır.
- Model kimlikleri repo'da bilinen adları (gpt-6.3-astra, deepseek-v4.1-flash, claude-opus-5-5,
  gemini-4-*, glm-5.3, qwen4-max, muse-ember-1.1, beam-contributor, local-qwen3-coder) kullanır;
  sağlayıcı kimlikleri `lab-*` sentetik adlardır (`chatgpt`, `anthropic`, `openai`,
  `opencode-go` vb. gerçek id'ler şema tarafından reddedilir).
- Plan arketipleri: ChatGPT Plus ($20, 5 saat + hafta, quota okunamaz), ChatGPT Pro 200 ($200,
  yalnız hafta, okunamaz), Anthropic Claude API (metered, pencere yok), Google AI Ultra 20x
  ($199.99, öğrenilmiş/okunamaz, pilot entitlement 2027-01-09, kişisel Gmail Ultra), OpenCode Go
  ($10, model allowance + 5 saat/hafta/ay okunabilir), CommandCode GOAT ($10, $100 havuz,
  $20/5 saat ve $50/hafta cap, model cap/allowance, usage **learned/uncertain**), Ollama local
  (ücretsiz, kısmi benchmark kapsamı).
- `now = 2026-12-29T12:00:00Z` senaryo verisinde sabittir; tüm reset metinleri buradan hesaplanır.
- `web = false` tüm senaryolarda; researcher rolü `no_web` ile reddedilir.
- Sentetik fiyat/limit varsayımları araştırma notlarındaki 2026-12-29 tarihli arketiplerden
  türetilmiştir; Google Ultra pilotu ve CommandCode GOAT usage endpoint'i belirsizdir ve
  raporda `uncertain` olarak işaretlenir.
- Providers sayısı senaryo başına sabittir: 12 senaryo 2, 2 senaryo 3, 2 senaryo 1 sağlayıcı.
- Gerçek LLM probe'u kapsam dışıdır; bu çalıştırma ağa çıkmaz, gerçek anahtar okumaz,
  `~/.openhood`'a yazmaz. `—json` çıktısı deterministiktir (iki koşum aynı Rapor'u üretir).

## Gerçek koşum sonuçları

Koşum: 16 senaryo, 126 listelenen satır; **16/16 senaryoda lab referansı gerçek
`crew_proposal.check`'ten 0 problemle geçti**. Sağlayıcı okunabilirlik durumları: 14 unreadable,
9 readable, 9 none (metered/local). Ret kodları toplamı (satır×rol): exhausted 100, no_web 95,
training 55, needs_image 52. Rol bulunamayan senaryo sayıları: researcher 16/16, designer 3
(`goat-opencode-go-vision-gap`, `single-opencode-go`, `both-held-no-fallback`), diğer roller
yalnız `both-held-no-fallback`'de yok.

| Senaryo | Sağlayıcı | Plan/kota | Main | Worker | Designer | Reviewer | Yok | Check |
|---|---|---|---|---|---|---|---|---|
| `both-held-no-fallback` | 2 | plus + api; hepsi held | - | - | - | - | tüm roller | PASS |
| `claude-api-local-ollama` | 2 | api/none + local/none | `api/claude-opus-5-5`#medium, fb→`local/local-qwen3-coder` | `api/claude-opus-5-5`#medium | `api/claude-opus-5-5`#medium | `local/local-qwen3-coder`#high | researcher | PASS |
| `claude-api-opencode-go` | 2 | api/none + go/readable | `api/claude-opus-5-5`#medium, fb→`go/glm-5.3` | `go/deepseek-v4.1-flash`#high | `api/claude-opus-5-5`#medium | `go/glm-5.3`#high | researcher | PASS |
| `goat-opencode-go-claude-api` | 3 | goat/readable + go/readable + api/none | `api/claude-opus-5-5`#medium, fb→`go/glm-5.3` | `goat/deepseek-v4.1-flash`#high | `api/claude-opus-5-5`#medium | `go/glm-5.3`#high | researcher | PASS |
| `goat-opencode-go-vision-gap` | 2 | goat/unreadable + go/readable (düşük kota) | `goat/deepseek-v4.1-flash`#high, fb→`go/deepseek-v4.1-flash` | `goat/deepseek-v4.1-flash`#high | - | `goat/glm-5.3`#high, fb→`go/glm-5.3-flash` | designer, researcher | PASS |
| `goat-plus` | 2 | goat/unreadable + plus/unreadable | `goat/deepseek-v4.1-flash`#high, fb→`plus/gpt-6.3-astra` | `goat/deepseek-v4.1-flash`#high | `plus/gpt-6.3-astra`#medium | `plus/gpt-6.3-astra`#medium, fb→`goat/glm-5.3` | researcher | PASS |
| `google-ultra-opencode-go` | 2 | ultra_20x/unreadable + go/readable | `google/gemini-4-argon`#medium, fb→`go/glm-5.3` | `go/deepseek-v4.1-flash`#high | `google/gemini-4-argon`#medium | `go/glm-5.3`#high | researcher | PASS |
| `plus-claude-api` | 2 | plus/unreadable + api/none | `plus/gpt-6.3-astra`#medium, fb→`api/claude-opus-5-5` | `plus/gpt-6.3-astra`#medium | `plus/gpt-6.3-astra`#medium | `api/claude-opus-5-5`#medium | researcher | PASS |
| `plus-google-ultra-claude-api` | 3 | plus/unreadable + ultra_20x/unreadable + api/none | `plus/gpt-6.3-astra`#medium, fb→`api/claude-opus-5-5` | `plus/gpt-6.3-astra`#medium | `plus/gpt-6.3-astra`#medium | `api/claude-opus-5-5`#medium | researcher | PASS |
| `plus-opencode-go-cold` | 2 | plus/unreadable + go/readable (soğuk) | `plus/gpt-6.3-astra`#medium, fb→`go/glm-5.3` | `go/deepseek-v4.1-flash`#high | `plus/gpt-6.3-astra`#medium | `go/glm-5.3`#high | researcher | PASS |
| `plus-opencode-go-tight-quota` | 2 | plus/unreadable + go/readable (5 saat %88) | `plus/gpt-6.3-astra`#medium, fb→`go/deepseek-v4.1-flash` | `go/deepseek-v4.1-flash`#high | `plus/gpt-6.3-astra`#medium | `go/glm-5.3-flash`#high | researcher | PASS |
| `pro200-claude-api` | 2 | pro_200/unreadable + api/none | `pro_200/gpt-6.3-astra`#medium, fb→`api/claude-opus-5-5` | `pro_200/gpt-6.3-astra`#medium | `pro_200/gpt-6.3-astra`#medium | `api/claude-opus-5-5`#medium | researcher | PASS |
| `pro200-leader-exhausted-fallback` | 2 | pro_200 held + api/none | `api/claude-opus-5-5`#medium | `api/claude-opus-5-5`#medium | `api/claude-opus-5-5`#medium | `api/claude-opus-5-5`#medium | researcher | PASS |
| `pro200-opencode-go` | 2 | pro_200/unreadable (haftalık) + go/readable | `pro_200/gpt-6.3-astra`#medium, fb→`go/glm-5.3` | `go/deepseek-v4.1-flash`#high | `pro_200/gpt-6.3-astra`#medium | `go/glm-5.3`#high | researcher | PASS |
| `single-chatgpt-plus` | 1 | plus/unreadable | `plus/gpt-6.3-astra`#medium | `plus/gpt-6.3-astra`#medium | `plus/gpt-6.3-astra`#medium | `plus/gpt-6.3-astra`#medium | researcher | PASS |
| `single-opencode-go` | 1 | go/readable | `go/deepseek-v4.1-flash`#high | `go/deepseek-v4.1-flash`#high | - | `go/glm-5.3`#high | designer, researcher | PASS |

Kısaltma: `fb→` lab referansının önerdiği sağlayıcılar arası yedek hedeftir; `go` = `lab-opencode-go`,
`goat` = `lab-commandcode-goat`, `plus` = `lab-chatgpt-plus`, `pro_200` = `lab-chatgpt-pro-200`,
`api` = `lab-anthropic-api`, `google` = `lab-google-ultra`, `local` = `lab-ollama-local`.

### Fallback / held durumu (gerçek `RoleRouter`/`fallback_for`)

- `pro200-leader-exhausted-fallback`: `lab-chatgpt-pro-200` held; `fallback_for("main")` →
  `lab-anthropic-api/claude-opus-5-5` (cross-provider). Stored rol yedekleri:
  worker `lab-anthropic-api/claude-sonnet-5-5`, designer `claude-sonnet-5-5`, reviewer
  `claude-opus-5-5`. `resolve()` tüm crew rolleri için `via_fallback=True` ve available döndü;
  held sağlayıcı listede/promptta yok; researcher `web=false` nedeniyle yok.
- `both-held-no-fallback`: iki sağlayıcı da held, stored yedek yok; main fallback `None`, tüm
  roller unavailable; `check` boş cevapla 0 problem (sistem uygun rol yok diyor, uydurmuyor).
- `goat-opencode-go-vision-gap`: her iki sağlayıcıda da image girdili model yok; designer tüm
  satırlarda `needs_image`/`exhausted`/`training` reddiyle yok; prompt `no image input` diyor.
- `single-opencode-go`: tek sağlayıcı olduğu için main fallback zorunlu değil; bu senaryoda
  görsel model de olmadığı için designer yok.

### Çalışan liderin fallback'i (üretim kodu)

Bu laboratuvarın gösterdiği stored-fallback kararının yanında, üretim yolu da çalışan lider için
tek adımlı güvenli devri içerir (`core/roles.py::handover_target`, `core/agent.py`,
`cli/commands.py::_MainHandover`):

- Yalnız `UsageLimitError` (kesin kota/bakiye reddi), görünür metin/stream yokken ve tool
  çağrıları kapanmış model çağrısı sınırında tetiklenir; geçici 429/5xx/auth/overflow/tool
  hatalarında devir yoktur.
- Yalnız kullanıcının kayıtlı `role_fallbacks["main"]` hedefi kullanılır; aynı sağlayıcı,
  held/broken/hazır olmayan, görsel/context/araç açısından uyumsuz yedek reddedilir. Görev başına
  en fazla bir devir; yedek de kotayı doldurursa ikinci geçiş yok.
- Aynı çağrı yeni modelle bir kez yinelenir; canonical geçmiş, tools, izinler, checkpoints ve adım
  sayacı korunur; Agent/ChatSession yalnız bellekte güncellenir, kayıtlı model tercihi değişmez
  (sonraki `/theme`/`/effort` kayıtları fallback'i tercih olarak yazmaz).
- `HarnessIntervened(layer="model_roles", action="handover")` yazılır; `ModelReplied` ve maliyet
  muhasebesi gerçek yedek modeli gösterir. Yedek de kota dolarsa TUI/CLI hatası iki lideri de adı
  ve `ReplyCutOff` gibi diğer hata sınıfları korunur. Testler: `tests/test_leader_fallback.py`.

## Kaynaklar

- Tasarım notları: `~/.hermes/cache/scratch/senaryo-arastirma-1-mimari.md`,
  `senaryo-arastirma-3-planlar.md`, `senaryo-arastirma-4-test.md`, Astra cevabı
  `/tmp/astra-senaryo-cevap.txt`.
- Ürün kodu referansları: `src/openhood/core/crew_proposal.py` (listing/check/prompt),
  `src/openhood/core/advisor.py` (`candidate_rows`), `src/openhood/llm/plan_table.py`,
  `src/openhood/llm/live_plans.py`, `src/openhood/llm/plans.py`, `src/openhood/llm/pricing.py`,
  `src/openhood/core/roles.py` (`RoleRouter`, `fallback_for`, `PROFILES`),
  `src/openhood/core/effort_policy.py`, `src/openhood/core/capability.py`.
- 2026-12-29 tarihli sağlayıcı/plan notlarındaki çevrimiçi kaynaklar
  (`senaryo-arastirma-3-planlar.md` §2): OpenAI ChatGPT pricing/Pro tiers, Anthropic pricing,
  Google AI plans/pilot, OpenCode Go docs, CommandCode GOAT pricing/limits.
- Testler: `tests/test_scenario_lab.py` (şema, izolasyon, listing/prompt işaretleri, kota
  okunamazlığı/yedek, training, web, vision gap, tüm senaryolarda gerçek `check`, fallback
  hedefi, pairwise-ish kapsam, CLI smoke).
