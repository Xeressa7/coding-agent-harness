# Senaryo laboratuvarı — 2026-12-29 (hybrid gerçek snapshot, dürüst sonuç taksonomisi)

Bu rapor `feat/senaryo-lab` üzerindeki deterministik senaryo laboratuvarının **gerçek koşum
çıktısıdır**. **Seçimler lab referansıdır**: ürün seçicisi değildir, canlı LLM model tavsiyesi
değildir ve bağımsız kalite ölçümü değildir (`quality = not_assessed`). Gerçek model kimliği
taşıyan modellerin yetenek/fiyat/context/input bilgileri artık yalnızca sürümlenmiş gerçek
snapshot'tan gelir; gerçek model kimliği altında sentetik benchmark skoru yoktur.

## Nasıl çalıştırılır

```bash
uv run openhood scenario list
uv run openhood scenario list --json
uv run openhood scenario run plus-opencode-go-cold
uv run openhood scenario run plus-opencode-go-cold --json
uv run openhood scenario run                 # tüm senaryoların özet tablosu
uv run pytest -q tests/test_scenario_lab.py tests/test_scenario_probe.py  # ağsız, LLM'siz
```

Gerçek LLM probe'u (CI dışı; açık bütçe ve model zorunlu; `--out` verilmezse dosya yazılmaz):

```bash
uv run openhood scenario probe plus-claude-api goat-plus \
  --llm opencode-go/deepseek-v4.1-flash --effort high \
  --runs 3 --max-usd 5 --out /tmp/scenario-probe.json
```

- `--llm provider/model` ve `--max-usd` zorunludur; `--max-usd` yoksa/0 ise ağa çıkmadan
  reddedilir. Tahmini maliyet (prompt uzunluğu + `MAX_ATTEMPTS` = 3 deneme + çıktı rezervi) çağrılardan önce
  hesaplanır; tavanı aşarsa hiç çağrı yapılmaz. Çağrı sonrası gerçek maliyet `usage` + fiyatla
  toplanır; tavan aşılırsa sonraki koşular durdurulur ve mesaj yazılır. `usage` gelmezse maliyet
  izlenemediği için probe durur.
- Sağlayıcı adaptörü üretim `openhood.llm.providers.readiness` / `make_llm` yoluyla kurulur
  (anahtar/ortam mevcut mekanizmalardan gelir; sabit anahtar yoktur). Prompt/liste senaryo
  `world()`'ünden üretilir; cevap gerçek `crew_proposal.ask`/`check` döngüsünden geçer.
- Kaydedilen alanlar: senaryo adı/prompt hash'i, sağlayıcı/model/effort, ham cevap ve her
  denemenin parse/pick/problem/usage/maliyet/gecikmesi, doğrulama, `outcome`/`feasible`/
  `degraded_reasons`/`quality`, toplam maliyet ve durdurma nedeni. Çıktı lab raporundan ayrıdır
  ve tabloda "Real LLM probe — not the lab reference; quality not assessed" yazar.
- Testler async LLM enjekte eder; varsayılan suite ağa çıkmaz, gerçek anahtar okumaz.

## Capability snapshot (hybrid varsayılan)

- Dosya: `src/openhood/scenario/data/capability_snapshot.json` (üretim betiği scratch'te,
  repoya yalnız snapshot + yükleyici girer). Deterministik JSON: `sort_keys`, sabit girinti.
- `captured_at`: `2026-12-29T09:25:08+00:00`.
- Kaynaklar:
  - OpenRouter katalogu `https://openrouter.ai/api/v1/models`, yerel cache
    `~/.openhood/openrouter.json` (`fetched = 2026-12-29T09:25:08+00:00`, 362 model):
    Artificial Analysis best-config indeksleri, Design Arena satırları, fiyat, context, input.
  - Scorecard `~/.openhood/scorecard.json` (`generated_at = 2026-12-29T09:24:52+00:00`, 17
    satır): Terminal-Bench 4.1 (harness + giriş tarihi), AA Intelligence satırları.
    Kaynak URL'ler arasında `https://www.tbench.ai/leaderboard` ve
    `https://artificialanalysis.ai/leaderboards/models` vardır.
- Kapsam: varsayılan model listesindeki 17 id'den **13'ü snapshot'ta gerçek kanıta sahip**;
  4'ü kanıtsız: `gemini-4-vega`, `gemini-4-lumen` (gerçek isimli, yerel cache'lerde yok →
  doğrulanmış benchmark yok, rol uyumu yok, fiyat/context/input bilinmiyor),
  `beam-contributor` ve `local-qwen3-coder` (senaryo verisi olan eğitim/yerel modeller;
  benchmark taşımaz). Ayrıca yalnız sentetik mod için 3 `sim-*` model vardır.
- Snapshot satırındaki `evidence` alanı her sinyalin kaynak/URL/tarihini taşır; rapor JSON'unda
  `listed[].bench_source` (`snapshot` / `synthetic-scenario` / boş), `snapshot_model` ve
  `evidence` yer alır; Markdown satırlarında `Evidence` kolonu vardır.
- Sentetik modeller yalnızca `sim-*` kimlikleriyle ve yalnız
  `capability_mode = "synthetic"` senaryolarda kullanılabilir (`lab-sim-lab` test fixture'ı);
  gerçek isimli bir modele `models.toml` içinde `bench`/`price`/`context`/`inputs` yazmak
  şema hatasıdır. Varsayılan hybrid senaryolarda sentetik skorlu satır yoktur.

### Snapshot'taki 13 model (gerçek cache değerleri; fiyat $/1M giriş/cache/çıkış)

| Model | Source model | AA-I | AA-CA | TB 4.1 (harness/tarih) | Design Arena Elo (kategori) | Context | Fiyat | Kanıt |
|---|---|---:|---:|---|---|---:|---|---|
| `claude-haiku-5-5` | `anthropic/claude-haiku-5.5` | 34 | 30 | - | 1336 (13) | 1000000 | 0.1/0.01/0.5 | openrouter 2026-12-29 |
| `claude-opus-5-5` | `anthropic/claude-opus-5.5` | 55 | 58 | - | 1442 (16) | 1000000 | 4/0.2/20 | openrouter 2026-12-29 |
| `claude-sonnet-5-5` | `anthropic/claude-sonnet-5.5` | 52 | 56 | - | 1416 (16) | 1000000 | 2/0.1/10 | openrouter 2026-12-29 |
| `deepseek-v4.1-flash` | `deepseek/deepseek-v4.1-flash-1214` | 40 | 49 | 56.97 (Claude Code, 2026-12-14) | 1408 (10) | 1048576 | 0.015/0.0003/0.06 | openrouter+scorecard 2026-12-14..2026-12-29 |
| `gemini-4-argon` | `google/gemini-4-argon` | - | 45 | - | 1390 (15) | 1048576 | 4/0.2/20 | openrouter 2026-12-29 |
| `glm-5.3` | `z-ai/glm-5.3` | - | 40 | 41.21 (Claude Code, 2026-08-14) | 1410 (14) | 1048576 | 0.45/0/2 | openrouter+scorecard 2026-08-14..2026-12-29 |
| `glm-5.3-flash` | `z-ai/glm-5.3-flash` | 26 | 37 | - | 1321 (9) | 1048576 | 0.075/0.015/0.25 | openrouter 2026-12-29 |
| `gpt-6-luna` | `openai/gpt-6-luna` | 24 | 26 | 15.15 (Codex, 2026-09-22) | - | 1050000 | 0.1/0.01/0.5 | openrouter+scorecard 2026-09-22..2026-12-29 |
| `gpt-6.2-sol` | `openai/gpt-6.2-sol` | 54 | 50 | 61.52 (Codex, 2026-11-17) | - | 1050000 | 2/0.1/10 | openrouter+scorecard 2026-11-17..2026-12-29 |
| `gpt-6.3-astra` | `openai/gpt-6.3-astra` | 61 | 55 | 68.18 (Codex, 2026-12-11) | 1621 (13) | 1050000 | 8/0.4/40 | openrouter+scorecard 2026-12-11..2026-12-29 |
| `kimi-k3.1-pro` | `moonshotai/kimi-k3.1-pro` | 43 | 49 | - | 1408 (17) | 1048576 | 0.3/0.15/8 | openrouter 2026-12-29 |
| `muse-ember-1.1` | `meta/muse-ember-1.1` | 37 | 46 | - | - | 1048576 | 0.07/0.002/0.35 | openrouter 2026-12-29 |
| `qwen4-max` | `qwen/qwen4-max` | 39 | - | - | - | 1000000 | 1.425/0.07125/4.275 | openrouter 2026-12-29 |

Not: Snapshot yerel cache'in kopyasıdır, mutlak gerçek değildir; tüm değerlerin kaynağı ve
tarihi `evidence` içinde durur. Cache'te olmayan model için skor/fiyat uydurulmaz.

## Dürüst sonuç taksonomisi

`PASS` artık başarı anlamına gelmez. Her senaryo raporu şu alanları taşır:

- `valid`: lab referans cevabı gerçek `crew_proposal.check`'ten 0 problemle geçti mi?
- `feasible`: çekirdek roller (`main` + `worker`) seçilebildi mi?
- `degraded_reasons`: güvence eksikleri (`missing_reviewer`, `missing_designer`,
  `vision_missing`, `reviewer_not_independent`, `reviewer_family_conflict`,
  `same_model_critical_roles`, `leader_worker_unverified`,
  `missing_verified_benchmark_leader|worker|reviewer`, `missing_main|worker`).
- `outcome`: `INVALID` (check problemi) / `INFEASIBLE` (main+worker yok) / `DEGRADED`
  (uygun ama güvence eksiği var) / `FEASIBLE` (check geçer, çekirdek var, bilinen eksik yok).
- `quality = not_assessed`: lab referansı bağımsız kalite ölçümü değildir.
- `informational_reasons`: ör. `researcher_unavailable_no_web` (`web=false`; degraded sayılmaz).
- Provider satırlarında plan/ücret bilgisi (`fee_text`, `monthly_usd`, `pool_usd`, `uncertain`).

## Gerçek deterministik koşum (17 senaryo)

Komut: `uv run openhood scenario run` (ağ yok, dosya yok). Özet:

- Listelenen satır: **116**. Geçerli lab referansı: **17/17** (bu yalnız sözleşme kontrolüdür,
  kalite kanıtı değildir). Çekirdek kadro bulunabilen: **16/17**.
- Sonuç dağılımı: **FEASIBLE 6**, **DEGRADED 10**, **INFEASIBLE 1**, **INVALID 0**.
  `both-held-no-fallback` → INFEASIBLE (boş cevap check'ten geçer ama main/worker yok).
  `single-chatgpt-plus` → DEGRADED (`same_model_critical_roles`, `reviewer_not_independent`).
  `goat-opencode-go-vision-gap` → DEGRADED (`missing_designer`, `vision_missing`, ...).
- Degraded neden sayıları: `same_model_critical_roles` 10, `reviewer_not_independent` 3,
  `missing_designer` 2, `missing_main`/`missing_worker`/`missing_reviewer` 1 (both-held),
  `missing_verified_benchmark_reviewer` 1, `vision_missing` 1.
- Bilgi nedeni: `researcher_unavailable_no_web` 16 senaryo (listed satırı olan her senaryo;
  degraded değil).
- Handover aşaması: `none` 15, `start_held` 1, `mid_task_simulated` 1.
- Kanıt kaynağı (satır): `snapshot` 103, `bench_source` yok (snapshot dışı model) 13,
  `synthetic-scenario` 0 (varsayılan hybrid senaryolarda).
- Sağlayıcı kota durumu: unreadable 15, readable 9, none 10. Ret kodları (satır×rol):
  `no_web` 95, `exhausted` 65, `training` 40, `needs_image` 11, `image_unknown` 5.

| Senaryo | Sağlayıcı | Planlar | Held | Aşama | Sonuç | Valid | Feasible | Degraded | Main | Worker | Reviewer | Yok |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `both-held-no-fallback` | 2 | plus, api | ikisi | none | INFEASIBLE | True | False | missing_main, missing_worker, missing_reviewer, missing_designer | - | - | - | tüm roller |
| `claude-api-local-ollama` | 2 | api, local | - | none | DEGRADED | True | True | missing_verified_benchmark_reviewer, same_model_critical_roles | `claude-opus-5-5` | `claude-opus-5-5` | `local-qwen3-coder` | researcher |
| `claude-api-opencode-go` | 2 | api, go | - | none | DEGRADED | True | True | same_model_critical_roles | `deepseek-v4.1-flash` | `deepseek-v4.1-flash` | `claude-opus-5-5` | researcher |
| `goat-opencode-go-claude-api` | 3 | goat, go, api | - | none | DEGRADED | True | True | same_model_critical_roles | `deepseek-v4.1-flash` | `deepseek-v4.1-flash` | `claude-opus-5-5` | researcher |
| `goat-opencode-go-vision-gap` | 2 | goat(text), go(text) | - | none | DEGRADED | True | True | missing_designer, vision_missing, same_model_critical_roles, reviewer_not_independent | `glm-5.3` | `glm-5.3` | `glm-5.3` | designer, researcher |
| `goat-plus` | 2 | goat, plus | - | none | FEASIBLE | True | True | - | `deepseek-v4.1-flash` | `glm-5.3` | `gpt-6.3-astra` | researcher |
| `google-ultra-opencode-go` | 2 | ultra_20x, go | - | none | FEASIBLE | True | True | - | `deepseek-v4.1-flash` | `gemini-4-argon` | `glm-5.3` | researcher |
| `plus-claude-api` | 2 | plus, api | - | none | FEASIBLE | True | True | - | `gpt-6.3-astra` | `gpt-6.2-sol` | `claude-opus-5-5` | researcher |
| `plus-google-ultra-claude-api` | 3 | plus, ultra_20x, api | - | none | FEASIBLE | True | True | - | `gpt-6.3-astra` | `gpt-6.2-sol` | `claude-opus-5-5` | researcher |
| `plus-opencode-go-cold` | 2 | plus, go | - | none | DEGRADED | True | True | same_model_critical_roles | `gpt-6.3-astra` | `gpt-6.3-astra` | `deepseek-v4.1-flash` | researcher |
| `plus-opencode-go-tight-quota` | 2 | plus, go | - | none | DEGRADED | True | True | same_model_critical_roles | `gpt-6.3-astra` | `gpt-6.3-astra` | `deepseek-v4.1-flash` | researcher |
| `pro200-claude-api` | 2 | pro_200, api | - | none | FEASIBLE | True | True | - | `gpt-6.3-astra` | `gpt-6.2-sol` | `claude-opus-5-5` | researcher |
| `pro200-leader-exhausted-fallback` | 2 | pro_200, api | pro_200 | start_held | DEGRADED | True | True | same_model_critical_roles, reviewer_not_independent | `claude-opus-5-5` | `claude-opus-5-5` | `claude-opus-5-5` | researcher |
| `pro200-mid-task-handover` | 2 | pro_200, api | - | mid_task_simulated | FEASIBLE | True | True | - | `gpt-6.3-astra` | `gpt-6.2-sol` | `claude-opus-5-5` | researcher |
| `pro200-opencode-go` | 2 | pro_200, go | - | none | DEGRADED | True | True | same_model_critical_roles | `gpt-6.3-astra` | `gpt-6.3-astra` | `deepseek-v4.1-flash` | researcher |
| `single-chatgpt-plus` | 1 | plus | - | none | DEGRADED | True | True | same_model_critical_roles, reviewer_not_independent | `gpt-6.3-astra` | `gpt-6.3-astra` | `gpt-6.3-astra` | researcher |
| `single-opencode-go` | 1 | go (subset) | - | none | DEGRADED | True | True | same_model_critical_roles | `glm-5.3` | `glm-5.3` | `muse-ember-1.1` | researcher |

Kısaltmalar: `go` = `lab-opencode-go`, `goat` = `lab-commandcode-goat`, `plus` =
`lab-chatgpt-plus`, `pro_200` = `lab-chatgpt-pro-200`, `api` = `lab-anthropic-api`, `ultra_20x`
= `lab-google-ultra`, `local` = `lab-ollama-local`. Tam `provider/model` değerleri ve
gerekçeler `--json` çıktısında veya tek senaryo Markdown raporundadır.

### Start-held ve mid-task handover ayrımı

- **`pro200-leader-exhausted-fallback` (`handover_stage = start_held`)**: `lab-chatgpt-pro-200`
  başlangıçtan held; listede/promptta yok. Stored yedek `fallback_targets.main` =
  `lab-anthropic-api/claude-opus-5-5`. Varsayılan politika kapalı olduğundan
  `handover.code = policy_disabled`, hedef yok; bu bir başlangıç elemesidir, çalışan liderin
  görev ortası devri değildir. Sonuç: tüm roller Claude Opus'a düştüğü için DEGRADED
  (`same_model_critical_roles`, `reviewer_not_independent`).
- **`pro200-mid-task-handover` (`handover_stage = mid_task_simulated`)**: başlangıçta iki
  sağlayıcı da bağlı; ilk kadro `pro200` provider'ı ile kurulabilir. `mid_task_failure =
  ["lab-chatgpt-pro-200"]` sonrası gerçek `RoleRouter.handover_target` açık
  `[scenario.fallback_policy]` (`enabled`, `allow_metered`, `allow_cross_provider_data`,
  `max_cost_usd = 2.0`) ve senaryoda pinlenmiş `worker`/`reviewer` rolleriyle çalıştırılır:
  `target = lab-anthropic-api/claude-opus-5-5`, `code = handover`, `price_known = True`,
  `crew_integrity = verified`. Rapor bunu **`router_handover_target` simülasyonu** olarak
  etiketler: `simulated=True`, `agent_executed=False`, mesaj "router_handover_target
  simulation; Agent was not executed". Agent gerçekten çalıştırılmadı; tam mid-task swap
  üretim Agent davranışı taklit edilmeden bu katmanda gösterilmez.

### P0 fallback bütçe semantiği

`fallback_policy.max_cost_usd`, yedek lidere geçildikten sonra kullanıcı açıkça başka bir model
seçene kadar **aktif yedek çağrılarının toplamına** uygulanır; görev sınırında sıfırlanmaz.
Yedek metered modelde `usage` gelmezse maliyet tavanı denetlenemediği için görev
`HandoverBudgetExceeded` ile durur (sessizce devam etmez).

### Negatif kontroller (gerçek `crew_proposal.check` reddi; testlerde)

`tests/test_scenario_lab.py::test_negative_controls_are_rejected_by_real_check` gerçek
snapshot satırlarıyla bilerek hatalı cevapları üretir ve gerçek `check` reddeder:

| Kontrol | Kurgu | Beklenen/doğrulanan ret |
|---|---|---|
| Zayıf lider | `gpt-6-luna` lider, `gpt-6.2-sol` işçi (`plus-claude-api`) | `main: leader is weaker than worker on shared coding/agentic evidence` |
| Aynı aile denetçi | Denetçi `gpt-6.2-sol` (bağımsız Claude adayı varken) | `reviewer: must be another model family ...` |
| Pahalı işçi | `gpt-6.2-sol` (mid) işçi; ucuz yakın `deepseek-v4.1-flash` mevcut | `worker: takes half the work; a cheaper candidate with close verified worker fit ...` |
| Doğrulanmamış denetçi | Denetçi `gemini-4-vega` (snapshot dışı, skorlu aday varken) | `reviewer: has no verified benchmark score while scored candidates exist` |

Kural kodu sağlayıcı/model adına özel değildir; yalnız senaryo verisi gerçek model
kimliklerini kullanır.

## Gerçek LLM probe (`opencode-go/deepseek-v4.1-flash#high`)

Lab referansından ayrı, gerçek üretim prompt/listesi ve gerçek adaptörle koşulan probe
sonuçları (her senaryo için 1 koşu; kural ihlali olursa en fazla 3 deneme; `--max-usd` çoğu
koşuda 2, birkaç tek-senaryo tekrarında 1; tablo her senaryonun en son koşusunu farklı probe
batch'lerinden birleştirir, tek bir 17'lik koşum değildir):

| Senaryo | Sonuç | Lider / İşçi / Tasarımcı / Denetçi | Deneme | Not |
|---|---|---|---|---:|---|
| `plus-claude-api` | FEASIBLE | Astra#medium / Sol#medium / Claude Sonnet#medium / Claude Sonnet#high | 1 | son iterasyonda iki sağlayıcı da kullanıldı |
| `pro200-claude-api` | FEASIBLE | Astra#medium / Sol#medium / Claude Opus#medium / Claude Sonnet#high | 1 | Pro 200 haftalık |
| `plus-google-ultra-claude-api` | FEASIBLE | Astra#medium / Sol#medium / Claude Sonnet#medium / Claude Sonnet#high | 1 | Google modeli kanıtı eksik olduğu için seçilmedi |
| `pro200-mid-task-handover` | FEASIBLE | Astra#medium / Sol#medium / Astra#medium / Claude Sonnet#high | 1 | ayrı router fallback simülasyonu |
| `plus-opencode-go-cold` | DEGRADED | Astra#medium / DeepSeek#high / Astra#medium / — | 2 | `missing_reviewer`; GPT + OpenCode Go |
| `google-ultra-opencode-go` | DEGRADED | DeepSeek#high / DeepSeek#high / DeepSeek#high / — | 2 | `missing_reviewer`, `same_model_critical_roles` |
| `goat-plus` | DEGRADED | Astra#medium / GOAT DeepSeek#high / Astra#medium / — | 1 | `missing_reviewer`; GOAT okunamayan kota |
| `pro200-opencode-go` | DEGRADED | Astra#medium / DeepSeek#high / Astra#medium / — | 2 | `missing_reviewer` |
| `goat-opencode-go-claude-api` | DEGRADED | GOAT DeepSeek#high / GOAT DeepSeek#high / Claude Opus#medium / Claude Sonnet#high | 1 | `same_model_critical_roles` |
| `claude-api-opencode-go` | DEGRADED | DeepSeek#high / DeepSeek#high / Claude Opus#medium / Claude Sonnet#high | 2 | `same_model_critical_roles` |
| `claude-api-local-ollama` | DEGRADED | Claude Opus#medium / Claude Sonnet#medium / Claude Sonnet#medium / local-qwen#high | 1 | `missing_verified_benchmark_reviewer` |
| `single-opencode-go` | DEGRADED | Muse#high / Muse#medium / Muse#medium / GLM#high | 2 | `same_model_critical_roles` |
| `single-chatgpt-plus` | DEGRADED | Astra#medium / Sol#medium / Astra#medium / Sol#high | 1 | `same_model_critical_roles`, `reviewer_not_independent` |
| `plus-opencode-go-tight-quota` | DEGRADED | Sol#high / DeepSeek#high / Astra#medium / — | 2 | `missing_reviewer` |
| `pro200-leader-exhausted-fallback` | DEGRADED | Claude Opus#medium / Claude Sonnet#medium / Claude Sonnet#medium / Claude Opus#medium | 1 | start-held; `reviewer_not_independent` |
| `goat-opencode-go-vision-gap` | DEGRADED | GLM#high / GLM#high / — / GLM#high | 1 | `missing_designer`, `vision_missing`, `reviewer_not_independent` |
| `both-held-no-fallback` | INFEASIBLE | — / — / — / — | 1 | tüm sağlayıcılar held |

Toplam final probe dağılımı: **FEASIBLE 4, DEGRADED 12, INFEASIBLE 1, INVALID 0**
(Çok turlu probe harcaması yaklaşık `$0,3`; ChatGPT/Astra probe'u ChatGPT kotası nedeniyle
çağrı yapamadan durdu, sonuç sayılmadı.)

### Probe sonrası genel düzeltmeler (model/sağlayıcı adına özel kural yok)

İlk gerçek probe turlarında 6 senaryo `INVALID` kaldı; hepsi aynı sınıftı: model, birbirini
dışlayan kısıtlar (lider≥işçi, işçi maliyeti, denetçi ailesi/yetkinliği, okunamayan kota için
yedek) arasında kaldı ve ya aynı aileden/çok zayıf denetçi seçti ya da olmayan bir yedeği
uydurdu. Düzeltmeler genel ilkelerle yapıldı:

- Aday satırında `family:` ve `shared core score:` görünür; prompt, lider/işçi karşılaştırmasında
  bu skoru kullanmayı, işçiyi önce seçmeyi, denetçi bağımsızlığının küçük yetenek farkından önce
  geldiğini ve uygun aday yoksa rolün atlanmasını söylüyor.
- `crew_proposal.check`, denetçi için aile/yetkinlik/yedek kurallarını karşılayan hiçbir aday
  yoksa **denetçinin atlanmasını** kabul ediyor (missing reviewer = DEGRADED); varsa seçilmesini
  istiyor. Kural kodu sağlayıcı/model adı içermiyor.
- `ask` en fazla 3 deneme yapıyor (ilk cevap + iki kural düzeltmesi); son denemede de model
  kural ihlalini düzeltemezse rapor `INVALID` kalıyor, sessizce zayıf seçim kabul edilmiyor.
- Bu düzeltmelerden sonra koşulan tüm probe senaryolarında `INVALID` yok; kalan `DEGRADED`
  sonuçlar gerçek kısıtları (bağımsız denetçi yok, aynı model birden çok kritik rolde, kanıtsız
  yerel denetçi, held sağlayıcı) dürüstçe raporluyor.

## Lab bileşenleri

- `src/openhood/scenario/snapshot.py` — sürümlü snapshot yükleyici/doğrulayıcı; `CapabilityFacts`
  üretimi gerçek `core/capability.py` skorlama mantığıyla yapılır.
- `src/openhood/scenario/schema.py` — TOML/veri modeli; gerçek isimli modellerde
  `bench`/`price`/`context`/`inputs` yasak (snapshot'tan gelir); `sim-*` yalnız
  `capability_mode = "synthetic"`; `handover_stage`, `mid_task_failure`, `roles`,
  `[scenario.fallback_policy]` doğrulanır.
- `src/openhood/scenario/world.py` — global durum snapshot/restore; `RoleRouter` ile stored
  fallback ve `handover_target` simülasyonu; `start_held` / `mid_task_simulated` ayrımı.
- `src/openhood/scenario/build.py` — senaryoyu gerçek `plan_table`, `live_plans`, `ModelInfo`,
  `Candidate`, `LimitWindow`, `CapabilityFacts` ve `crew_proposal.listing`'e derler.
- `src/openhood/scenario/evaluate.py` — lab referansı + gerçek `check`; dürüst sonuç
  taksonomisi, snapshot metadata ve kanıt kolonları; JSON + Markdown.
- `src/openhood/scenario/probe.py` + `cli.py` — gerçek LLM probe'u ve `openhood scenario
  list|run|probe` komutları.
- `src/openhood/scenario/data/` — `capability_snapshot.json`, `models.toml`, `providers.toml`,
  17 senaryo TOML'i (`pro200-mid-task-handover` dahil).
- Plan/kota arketipleri senaryo verisidir: Google Ultra pilotu ve CommandCode GOAT usage
  uç noktası `uncertain` işaretlidir; sağlayıcı kimlikleri `lab-*` sentetik, gerçek `PROVIDERS`
  id'leri şema tarafından reddedilir.

## Sınırlar ve kaynaklar

- Bu koşum ürün kalitesi kanıtı değildir: 17/17 lab referansı check geçmesi, referans
  seçicinin kendi kurallarıyla tutarlılığıdır; gerçek danışman modeli ayrı LLM probe'uyla
  değerlendirilir. Probe sonuçları yukarıdaki ayrı bölümde; lab referans tablosuna karıştırılmaz.
- Snapshot değerleri 2026-12-29 yerel cache'lerinden; cache güncelliği/kalitesi ve
  benchmark'ların bağımsızlığı garanti edilmez. Eksik modeller için skor/fiyat uydurulmamıştır.
- `web = false` tüm senaryolarda; researcher yokluğu bilgi amaçlıdır, degraded değildir.
- Tasarım notları: `~/.hermes/cache/scratch/senaryo-arastirma-{1-mimari,3-planlar,4-test}.md`,
  `reports/senaryo-lab-2026-12-29/astra-degerlendirmesi.md`.
- Ürün kodu referansları: `src/openhood/core/crew_proposal.py`, `core/capability.py`,
  `core/roles.py` (`RoleRouter.handover_target`), `llm/providers.py`, `llm/pricing.py`.
- Testler: `tests/test_scenario_lab.py` (snapshot, sonuç taksonomisi, handover ayrımı, negatif
  kontroller, sentetik mod kapısı), `tests/test_scenario_probe.py` (fake LLM, bütçe, retry,
  parse hatası, CLI), `tests/test_fallback_policy.py` (P0 politika testleri korunur).
