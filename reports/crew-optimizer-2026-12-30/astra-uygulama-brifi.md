Sen Openhood projesinde daha önce CrewOptimizer tasarım kapısını değerlendiren Astra'sın. Şimdi PR-1 uygulama kapısındayız (commit öncesi). Tasarım kapısındaki kararın doğrultusunda lab-only exhaustive legacy CrewOptimizer referansı uygulandı; üretim `/model advise`, `check()`, `reference_answer()`, snapshot, LLM probe ve 27 Aralık kararı değiştirilmedi. Eleştirel denetle: PR-1 commit'e hazır mı, hangi P0'lar var, özellikle aşağıdaki iki şüpheli noktayı yorumla.

UYGULANANLAR (branch feat/crew-optimizer, commit yok):
- `src/openhood/core/crew_optimizer.py`:
  - `OptimizationRequest(listed, policy_version='legacy-v1', objective_version='legacy-lab-objective-v1', max_nodes=200_000, max_alternatives=2)`; `OptimizationResult(best, alternatives, status, search_stats, search_complete, optimality_proven, input_digest, policy_version, objective_version, validation_problems, declared_domain)`.
  - Saf deterministik; ağ/LLM/saat/global cache yok. Listed satırları kanonik sıralanır; digest sha256(listed + sürümler + arama ayarları).
  - Primary assignment: rol-uygun tüm satırlar üzerinde exhaustive; effort legacy `effort_hints` ile sabit (desteklenmiyorsa None); uygun satırı olmayan rol atlanır; reviewer için atlama seçeneği `check()`semantiğine bırakılır. Main+worker için `check()` üzerinde kısmi ön eleme var; dönen her kadro tam `check()` ile doğrulanıyor.
  - Fallback completion: legacy'nin zorunlu kıldığı roller (main + `quota_unreadable` roller) için tüm cross-provider adaylar denenir; okunabilir kotadaki opsiyonel fallback'ler emit edilmez. Mevcut kod, her primary için fallback seçenekleri arasında constraint-directed backtracking yapar ve ilk kanonik geçerli completion'ı döndürür; tam Cartesian product'ı dolaşmaz. Fallback seçimi outcome/cost bileşenlerini değiştirmiyor, yalnızca tie-break'te; rol bazlı fallback kısıtları primary sabitken bağımsız. README "exhaustive fallback" diyor.
  - Objective `legacy-lab-objective-v1`: (1) outcome rank FEASIBLE<DEGRADED<INFEASIBLE; (2) sabit sıralı assurance gap vektörü (len(degraded_reasons) değil); (3) gerekli rollerde unscored rol sayısı, sonra role-fit toplamı (centi); (4) unknown cost sayısı, sonra cost band rank toplamı; (5) kanonik tie-break (provider/model/effort/fallback). High effort kalite bonusu yok; abonelik bedeli kullanım maliyeti sayılmıyor.
  - Search 17 senaryoda tam: 38.763 primary node toplamı, 17.964 validator, 15.115 fallback'li validation, 17/17 `search_complete=true` ve `optimality_proven=true`, ilk pass ~9,8 sn. Node limit aşılırsa `search_complete=false`, status UNKNOWN, optimality_proven=false.
- `scenario/evaluate.py`: mevcut rapor alanları korunarak `comparison` eklendi:
  - `selectors`: `legacy_reference` (mevcut reference_answer), `optimizer_reference`, `legacy_llm` (dokümanlı gerçek probe sonucu; canlı koşulmadı).
  - Her seçici: status, valid, validator_result/problems, feasible, degraded_reasons, picks, objective; optimizer için search_complete/optimality_proven/stats.
  - `avoidable_degradation`: legacy DEGRADED vakalarının kaçı optimizer'de FEASIBLE oldu; `objective_delta` ilk anlamlı fark; `input_digest`, policy/objective version, nodes, elapsed.
  - Legacy reference tablosu/sonucu değişmedi.
- Testler: yeni `tests/test_crew_optimizer.py` 14 test: sıra bağımsızlığı+digest, tie-break, 17 senaryo check kabulü + legacy baseline sabit (6 FEASIBLE/10 DEGRADED/1 INFEASIBLE/0 INVALID), küçük brute-force oracle eşitliği, legacy'den kötü olmama, incomplete search, sürüm/digest, exhaustive fallback testleri, unknown kanıt dokunulmazlığı, LLM çağrısı yokluğu, farklı alternatifler, outcome taksonomi eşleşmesi. Hedefli test: 179 passed, ruff/pyright temiz; tam suite + format check şu an arka planda koşuyor.
- `reports/crew-optimizer-2026-12-30/README.md`: gate kararı, scope, sözleşme, 17 senaryo tablosu, metrikler, sınırlar.

17 SENARYO SONUÇLARI:
- Legacy reference: 6 FEASIBLE / 10 DEGRADED / 1 INFEASIBLE / 0 INVALID.
- Optimizer: 11 FEASIBLE / 5 DEGRADED / 1 INFEASIBLE / 0 INVALID; 17/17 complete+optimality proven; INVALID 0.
- Legacy DEGRADED 10'un 5'inde optimizer FEASIBLE buldu (`avoidable_degradation=true`): claude-api-opencode-go, goat-opencode-go-claude-api, plus-opencode-go-cold, plus-opencode-go-tight-quota, pro200-opencode-go. 5'inde FEASIBLE yok (`false`). 7 senaryoda null.
- Objective ilk farkı: 5 outcome, 3 assurance_gaps, 1 role_fit_sum_centi, 6 tie_break, 2 null/equal.
- 16 senaryoda 2 farklı alternatif; both-held'de yok.

ŞÜPHELİ NOKTALAR:
1) `plus-opencode-go-cold`: legacy reference DEGRADED (main/worker/designer Astra aynı model) iken optimizer FEASIBLE seçti:
   - main: lab-chatgpt-plus/gpt-6.3-astra#medium (fallback lab-opencode-go/deepseek-v4.1-flash)
   - worker: lab-chatgpt-plus/gpt-6-luna#high (fallback deepseek)
   - designer: lab-chatgpt-plus/gpt-6.3-astra#medium
   - reviewer: lab-opencode-go/deepseek-v4.1-flash#high
   check'e göre geçerli; çünkü Luna ChatGPT Plus'ta cheap/ucuz bantta, Sol/DeepSeek gibi daha iyi işçiler ya pahalı (cheap candidate kuralı) ya da reviewer bağımsızlığını bozuyor. Sonuç: objective "FEASIBLE" ödülü için işçi yetkinliği GPT-6-Luna'ya (düşük benchmark) düşürüldü. Bu, legacy policy'nin "worker için mutlak yetkinlik tabanı yok" boşluğunun sonucu mu; yoksa PR-1 objective'inin/legacy policy'nin bilinen bir artefaktı mı? PR-1'de bunu "avoidable degradation" demek yanıltıcı mı? Commit öncesi objective/rapor/terminoloji değişmeli mi, yoksa PR-1 lab-only olduğu için bu artefakt açıkça belirtilip PR-3/policy v2'ye mi bırakılmalı? Ne önerirsin?
2) Fallback "exhaustive" beyanı: uygulama tam Cartesian ürünü değil; primary sabitken rol bazlı fallback kısıtları bağımsız ve objective'te fallback yalnız tie-break olduğu için kanonik ilk geçerli kombinasyon seçiliyor. README "tüm cross-provider adaylar üzerinde exhaustive" diyor; bu beyanı düzeltmeli miyiz, yoksa kodun constraint-directed araması yeterli mi? Astra "greedy olarak bulunan ilk geçerli fallback'in optimumu koruduğunu varsayma" demişti; bizim durumda bağımsızlık kanıtı var mı, test bunu kanıtlıyor mu?
3) Genel: PR-1 acceptance kriterlerinden eksik kalan var mı? Objective'in FEASIBLE-first + legacy kuralları "11 FEASIBLE" sonucunu iyileşme gibi sunma riski; rapor metrikleri; `legacy_llm` baseline dokümanlı; `optimality_proven = search_complete` beyanı (fallback ve objective domain dahil) dürüst mü?
4) Sonraki adım: PR-1'de kalıp commit mi, yoksa PR-1'e P0 düzeltme mi, yoksa doğrudan PR-2/PR-3'e mi geçilmeli? Senin tasarım kapısındaki sıralamanı koruyorum.

Beklediğim format: (a) kısa hüküm "PR-1 commit edilebilir mi / hangi P0", (b) weak-worker artefaktı için öneri ve gerekli metin/rapor değişikliği, (c) fallback exhaustive beyanı için öneri, (d) varsa diğer P0'lar, (e) sonraki adım. Türkçe, net, eleştirel; bana karşı çık.