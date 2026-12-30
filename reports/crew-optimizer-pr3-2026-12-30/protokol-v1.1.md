# PR-3 protokol v1.1 — errata ve dondurulmuş düzeltme

**Durum:** Phase A protokol v1 (`3fda3c9`) korunur; bu dosya v1.1 düzeltmesidir ve v1'in aşağıda belirtilen bölümlerini supersede eder. Hiçbir sonuç dosyası bu commit'ten önce yayımlanmamıştır; v1 ile üretilen iç sonuçlar geçersiz sayılır ve v1.1 ile yeniden üretilecektir.

**Frozen referanslar:** PR-1 `ebeaf6c`, PR-2 `69ac163`; v1 protokol commit'i `3fda3c9`; v1.1 errata commit'i bu dosyanın eklendiği commit'tir.

## 1. Düzeltilen tasarım hatası

v1 §5.4/§5.5/§5.6, `worker_alternative` ve `other_critical_alternative` havuzlarındaki ek satırların yalnız belirli kritik rollere aday olduğunu ve `declared_candidates` listesinin rol admissibility filtresi gibi davrandığını varsayıyordu. Phase B review'unda gerçek kod doğrulandı: `crew_proposal.fact_against()` / `listing()` main/worker/reviewer rolleri için role-özel refusal üretmez; refusal mekanizmaları (`training`, `not_included`, `exhausted`, designer image, researcher no_web) bu sentetik senaryolarda kullanılmaz. Bu nedenle bir senaryonun bağlı provider havuzundaki tüm satırlar main/worker/reviewer için adaydır. v1'in "worker-alt main/reviewer adayı değildir", "orion-review worker değildir" ve benzeri ifadeleri desteklenen domainle çelişir; v1 ile üretilen rol-seçim sonuçları bu yanlış semantiğe dayandığı için yayımlanmamıştır/superseded'dır.

Bu hata production kodunda değil, PR-3 protokolünün sentetik domain varsayımındadır. Düzeltme production `check()`/`crew_proposal`/snapshot davranışını değiştirmez; sentetik manifestin açıklayıcı alanlarını ve testlerini gerçek davranışa uydurur.

## 2. Dondurulmuş düzeltme: candidate pool semantiği

v1.1'den itibaren:

- `candidate_topology` bir **pool composition** eksenidir; rol admissibility filtresi değildir. Üç seviyenin girdi anlamı:
  - `narrow`: bağlı provider havuzunda yalnız designated seed satırlar (main + worker + reviewer) bulunur.
  - `worker_alternative`: havuza `solaris-worker-alt` satırı eklenir (bench/fiyat girdisi aynen v1 tablosundadır). Bu satır havuzdaki diğer satırlar gibi main/worker/reviewer için adaydır; "worker-only" değildir.
  - `other_critical_alternative`: havuza `orion-review` satırı eklenir; bağımsız `orion` family'sindedir ve yine tüm kritik roller için adaydır; "reviewer-only" değildir.
- `declared_candidates` alanı artık **designated seed** anlamındadır: `critical_role_identity` (`shared`: designated main seed ve designated worker seed aynı model id; `distinct`: farklı model id) ilişkisini ve pair tasarımını tanımlar. Bir assignment'ın seçilen main/worker/reviewer rolleri designated seed satırlarından farklı olabilir; bu v1.1'de hata değil, gerçek domain davranışıdır. Manifestte alan adı `declared_candidates` korunabilir fakat anlamı bu şekilde dokümante edilir; karışıklığı önlemek için manifest kayıtlarına `designated_candidates_note` eklenir.
- `critical_role_identity` ekseni yalnız designated seed main/worker model id eşitliğini/farklılığını tanımlar; gerçek seçimde aynı model id'nin farklı rollere atanması mevcut `check()`/assessment kurallarına göre değerlendirilir (`same_model_critical_roles` exact model id karşılaştırmasıdır).
- 24 factorial hücresinin girdi havuzları (hangi model satırları, bench vektörleri, fiyatlar, provider) değişmez; yalnız rol-topolojisi iddiası kaldırılır ve testler gerçek admissibility'yi doğrular. 32 scenario ID ve model girdileri korunur.
- 4 matched pair (E1–E4) minimal-change kuralları (§5.6–5.7) aynen geçerli olmaya devam eder. E4'ün "reviewer-admissible candidate present/absent" ekseni capability/family admissibility üzerinden tanımlıdır; E4 control/intervention'da pool'daki tüm satırların aday olması beklenir ve `reviewer_admissible=false` doğal `missing_reviewer` omission yolunu temsil eder.

## 3. Zorunlu ek açıklamalar

### 3.1 Opportunity-cost structural unreachability notu

Referans `profile:W` (known_required, worker-fit-first, tie-break legacy objective/tie-break) tanımı gereği, hedef gap'i taşıyan W assignment'ına karşı aynı worker-fit ile daha iyi legacy objective'ye sahip veya daha yüksek worker-fit'li, hedef gap'i kaldıran ve yeni gap eklemeyen bir alternatif zaten W tarafından seçilmiş olurdu. Bu nedenle `ZERO_FIT_LOSS` ve `FIT_IMPROVEMENT_AVAILABLE` sınıfları bu frozen W referansı için yapısal olarak erişilemezdir (pratikte 0 gözlenmesi ampirik bir bulgu değildir). Bu iki sınıf yine de sözleşmede tanımlıdır ve bağımsız oracle fixture testleriyle doğrulanır; 32 senaryoluk suite bu sınıfları üretmek için değiştirilmez. Rapor/README bu notu opportunity-cost bölümünde açıkça taşır.

### 3.2 `unexplained_exclusions` gerçek türetilmiş metrik olmalı

`unexplained_exclusions` sabit `0` olamaz. Değer, beklenen evaluation kayıtları (`32 × 12 = 384`) ile gerçek kayıt/status tablolarından türetilir: `missing` (hiç kaydı olmayan beklenen senaryo/profile çiftleri), `errors` (error status'lu kayıtlar) ve açıkça sınıflandırılmış exclusion'lar dışında kalan fark; her exclusion nedeni ve sayısı raporlanır. Test, kayıt kümesini bozarak metriğin sıfırdan farklı olabildiğini doğrular. Rapor bu metriği ölçülen gate olarak sunar.

### 3.3 Provenance ve rapor doğruluğu

- `frozen_pr2_golden.json` yeni golden değildir; PR-2 frozen artifact'ının `69ac163`'ten türetilmiş doğrulama anlık görüntüsüdür. Kayıt `source_commit=69ac163` ve `not_a_new_golden=true` provenance'ı taşır; protocol §2'deki "frozen artifact'ı yeni golden kabul etme" kuralına uyulur.
- `evaluation_code_revision` Phase B değerlendirme kodunu içeren commit'e eşit olmalıdır. Phase B kodu commit edildikten sonra rapor/README yeniden üretilir; commit öncesi dirty HEAD değeri final artifact'ta bırakılmaz.
- `profile_definition_drift`, aynı fonksiyonun kendi çıktısıyla karşılaştırılmasından değil manifestteki dondurulmuş 12 digest ile güncel 12 digest karşılaştırılarak hesaplanır.
- Markdown rapor, worker-fit/regret dağılımı iddiasını (raw/min/median/maximum) gerçekten gösterir; yalnız min/median/max seçili fit ile "raw" iddiası bırakılmaz. Worst regret ve raw değerler insan raporuna eklenir veya iddia daraltılır.
- `test_synthetic_protocol.py` içindeki dead/koşulsuz assert kaldırılır ve yerine gerçek manifest/admissibility assertion'ı yazılır.
- Rapor/README, v1.1 semantiğini ve v1.1 protokol commit'ini referans alır; v1'nin yanlış rol-exclusivity ifadeleri/`designated candidates are not ...` metinleri artık kullanılmaz.

## 4. Değişmeyenler

Frozen PR-1/PR-2 sonuçları, 12 frozen profil, 17+32 senaryo ayrımı, 204+384 değerlendirme, gap registry'nin 12 kodu, opportunity-cost 7 sınıfı, `product_severity=null`, task-type deferral, production checklist, NO-GO listesi ve tüm acceptance/invariant'lar v1'deki gibidir. Bu errata yalnız yukarıdaki tasarım hatası ve rapor/provenance eksiklerini düzeltir; sonuçlar görüldükten sonra grid/profile/senaryo girdisi değiştirilmez.
