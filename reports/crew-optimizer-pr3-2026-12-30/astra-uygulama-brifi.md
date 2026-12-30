Sen Openhood PR-3 tasarım kapısında daraltılmış kapsamla GO veren Astra'sın. PR-3 Phase A + v1.1 errata + Phase B uygulaması hazır; commit öncesi son uygulama kapısındayız. Kısa net hüküm ver: commit GO mu, P0 var mı?

DURUM:
- Frozen protocol v1 `3fda3c9`; Phase B review'unda v1'in `declared_candidates` rol-exclusivity varsayımının gerçek `crew_proposal.listing()/fact_against()` semantiğiyle çeliştiği bulundu (main/worker/reviewer için role-özel refusal yok; havuzdaki tüm satırlar kritik roller için aday). Sonuçlar yayımlanmadan v1.1 errata donduruldu ve ayrı commit edildi: `6c7efe0` (`protokol-v1.1.md`); v1 iç sonuçları superseded. v1.1 `candidate_topology`'yi pool composition, `declared_candidates`'ı designated seed only olarak tanımlıyor; 32 senaryo girdisi/ID'leri değişmedi.
- Branch `feat/crew-optimizer-pr3`; production `/model advise`, check(), reference_answer(), snapshot, probe, crew_proposal/crew_optimizer/crew_tradeoff davranışı ve PR-1/PR-2 public API'leri değişmedi. Synthetic suite tamamen lab-only; default `scenario run/list/tradeoff` çıktıları aynı; yeni `openhood scenario synthetic run|report|manifest` explicit opt-in.

UYGULANANLAR:
- 32 sentetik senaryo manifesti (24 factorial + 8 matched pair), 12 frozen profil; `scenario/synthetic/{manifest,gap_registry,runner,opportunity_cost,certificates,evidence_map,analysis,metrics,report}.py`; `world.py`'ye opsiyonel lab-only models/profiles override (default birebir aynı); CLI synthetic alt komutları.
- Gap registry: gerçek 12 `ASSURANCE_GAP_ORDER` kodu; non-gap alanlar ayrı; `product_severity=null`; kanıtsız severity/ranking yok.
- Opportunity cost: referans W, C_s alternatifleri, iki cost scope (`unconstrained`, `non_increasing`), 7 sınıf, witness doğrulaması; yapısal erişilemezlik notu (`ZERO_FIT_LOSS`/`FIT_IMPROVEMENT_AVAILABLE` W için theorem; 0 ampirik bulgu değil) JSON/summary/README'de.
- Evidence map 6 satır hepsi `Undecided`; production checklist 10 konu; 13 bölümlü rapor; zorunlu limitation cümlesi; yasaklı promotional/holdout dili yok.
- v1.1 düzeltmeleri: manifestte designated_candidates_note + rol-exclusivity metni temizliği; gerçek `listing()/fact_against()` admissibility testi ve role-swap legitimacy testi; `unexplained_exclusions` expected-384 vs kayıt/error/exclusion ledger'ından türetiliyor (perturbation testleri nonzero yapıyor); `profile_definition_drift` manifest declared digest vs güncel digest; `frozen_pr2_golden.json` `source_commit=69ac163`, `not_a_new_golden=true`; `evaluation_code_revision` git HEAD + dirty flag (commit sonrası README temiz hash ile yeniden üretilecek); raw/worst dağılım Markdown'da; dead assert temizlendi (küçük iki cleanup suggestion review'da kaldı, commit öncesi uygulanıyor).

SONUÇLAR (v1.1 yeniden üretim):
- Protocol v1.1 `crew-optimizer-pr3-protocol-v1.1` @ `6c7efe0`, sha256 `e535d3e0a7124d3503e783136815462b580742d2334f598ab4a9833255182872`; superseded v1 `3fda3c9` sha `7aefbe6f...`.
- Manifest sha256 `491d101013f3f874fc8a1730c9b0dd0bd8c117a7b806a8d297f647b12ac5bc14`; profile definitions sha `122e9c5a...`; result fingerprint `48e456f288d48edc55110728f38c529214caac60ab617fa17ed2ec0cd5bf45b5`.
- 384/384 değerlendirme; 0 missing/errors/derived unexplained exclusions; 32/32 search complete; 384/384 PROVEN; 12 profil drift 0; 32 unique ID; intra-suite ve frozen-17 exact structural duplicate 0; 4 pair tek normalize path diff; 820 admissible assignment.
- Profil matrisi: L/K/A(2000)/A(4000)/R(2000)/R(4000)/R(6000)/R(8000) her biri 20F/12D; W 12F/20D; A(6000)/A(8000)/A(10000) 32/32 `NO_GUARDRAIL_ADMISSIBLE_ASSIGNMENT`.
- Opportunity cost 66 kayıt: unconstrained NOT_APPLICABLE 12/NO_COMPARABLE 13/POSITIVE 8; non_increasing NOT_APPLICABLE 12/UNKNOWN_EVIDENCE 3/NO_COMPARABLE 11/POSITIVE 7; INCOMPLETE/FIT_IMPROVEMENT/ZERO 0 (structural note); exact 15, non-exact 51; witness all valid; delta aralığı 60..605 centi.
- Certificates 127 (96 guardrail-blocking, 16 selection-difference, 15 gap-opportunity); unknown worker-fit 6 assignment/1 senaryo; guardrail PASS/FAIL/UNKNOWN 814/0/6; strict UNKNOWN→PASS 0.
- Frozen PR-2 canonical full-output parity **true** (`9a6e2887...`), 17/204/2056/288/5 transition/L-vs-K 1 fark aynen; frozen 204 ve yeni 384 ayrı raporlanıyor; tek başarı oranına indirgenmiyor.

DOĞRULAMA:
- Bağımsız pre-commit review: ilk turda 3 blocker (rol topolojisi varsayımı, structural-unreachability notu, hard-coded unexplained_exclusions) bulundu; v1.1 fix sonrası odaklı re-review **passed=true**, security/logic blocker yok; 4 küçük suggestion (dead assert kaldı, dead if bloğu, golden metadata etiketi, dirty README revision) commit öncesi temizleniyor.
- Yeni+targeted testler 294 passed; synthetic 74 passed re-review'da; ruff check/format ve pyright temiz. Full suite şu an koşuyor (commit öncesi doğrulanacak).
- README v1.1 sayıları/hash'leriyle yeniden üretildi; commit sonrası temiz `evaluation_code_revision` ile bir kez daha regenerate edilecek.

SORULAR:
1) PR-3 v1.1 bu haliyle commit edilebilir mi? Varsa sadece blocking P0 söyle.
2) v1 tasarım hatasının v1.1 errata ile yönetimi (sonuçları yayımlamadan supersede, gerçek semantiği düzeltme, production'a dokunmama) yeterli ve dürüst mü?
3) Sonuçların yorumu: 32 senaryoda L/K/R'lerin 20F/12D, W'nun 12F/20D, A(6000+)'ın tamamen blocked olması; opportunity cost 66 kayıt ve 0/66 FIT_IMPROVEMENT/ZERO_FIT_LOSS (W için structural) beklenen/doğru mu; rapor bu sonuçları iyimser/yanıltıcı olmadan sunuyor mu?
4) Commit mesajı ve PR-4/sonraki adım için önerin ne? Türkçe, net, eleştirel; bana karşı çık.