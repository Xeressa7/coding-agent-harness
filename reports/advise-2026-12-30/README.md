# Production Advise PR-1 — uygulama notu

Mimari E uygulandı: deterministik kanıt/karar-destek motoru + kullanıcı seçimli tam taslak.
Yeni seçim politikası, otomatik kazanan, worker-fit floor, gap severity veya optimizer
objective'i eklenmedi. `crew_proposal.check` semantiği değiştirilmedi.

## Değişen parçalar

- `src/openhood/core/advise_evidence.py`
  - Saf snapshot → mevcut kadro, rol alternatifleri, check ayrımı.
  - Eksik benchmark `None` kalır, maliyet bilinmiyorsa `unknown`, kota okunamıyorsa
    `unreadable`; bunlar sıfır/ücretsiz/sınırsız/tükenmiş sayılmaz.
  - Effort kanıtı açık kapsamlı: mevcut capability model düzeyindedir (`model-level`),
    effort'a özgü tablo yokken başka effort'tan değer devralınmaz.
  - Deterministik sıralama yalnız nötr metadata anahtarlarına göre (ölçülmüş role-fit,
    maliyet, kota, bağlam, çekirdek skor vb.); sağlayıcı/model adı yalnız tüm metadata
    aynı olduğunda son kararlı görüntü sırası olarak kullanılır, tercih değildir. Snapshot
    model listesi ve `Listed` sırası da bu anahtarla kanonikleştirilir; permütasyon check
    sorunlarını ve fingerprint'i değiştirmez.
- `src/openhood/core/advise_draft.py`
  - `inspect`, `evaluate`, `compare`, `preview_apply` ortak sözleşmesi.
  - Taslak rol/fallback editörü, mevcut `crew_proposal.check` adaptörü, ham fark/ödünleşim
    çıktısı, tam apply önizlemesi ve snapshot+taslak fingerprint'i.
  - `apply` yalnız fingerprint'i kullanıcının gördüğüyle aynı ve check engeli olmayan tam
    taslağı yazar.
- `src/openhood/cli/commands.py`
  - `/model advise` ve `/model advise --rules` aynı deterministik paneli üretir; LLM çağırmaz.
  - `draft <rol> <provider/model[#effort]>`, `draft clear`, `draft reset`, `compare`,
    `apply`, `apply main` akışı eklendi. Eski `--rules apply` taslak yoksa reddeder.
  - `--propose` yalnız açık istekle eski `crew_proposal.ask` yolunu çağırır; sonucu taslak
    olarak panele verir, otomatik uygulamaz; hata/iptalde deterministik panel kalır.
  - Apply öncesi tazelik kontrolü, check tekrarı, tek yazım, katman açma ve loglama.
- `src/openhood/cli/copy.py`
  - Dört bölümlü terminal paneli (mevcut kadro, alternatifler, taslak değerlendirmesi,
    uygulama önizlemesi), Türkçe etiketler ve “görev başarısı garantisi değil” notu.
- `src/openhood/cli/desktop/crew.py`, `service.py`, `api.py`
  - Aynı yapılandırılmış rapor `/api/crew` içinde `advise` alanı ve `/api/crew/advise`
    uçlarıyla paylaşılır; eski `--propose` kadro akışı korunur.

## Doğrulama

- `tests/test_advise_evidence.py`: determinizm, sıralama/permutasyon, eksik kanıt/maliyet/kota,
  effort kapsamı, tek/çok sağlayıcı, yerel/bilinmeyen sağlayıcı, yeniden adlandırma, check
  ihlalleri, bağımlılık tekrar değerlendirmesi, önizleme/fingerprint, mimari sınır testi.
- `tests/test_advise_cli.py`: default/--rules eşitliği ve sıfır LLM, taslak seçimi, apply
  yazımı, stale config/girdi, check engeli, LLM hatası, yazım hatası, desktop köprüsü.
- Mevcut `crew_proposal.check` fixture'ları değiştirilmedi; CLI beklentileri yeni davranışa
  güncellendi. Eski `advisor.advise` modül kontratı testleri korunur.
- Çalıştırılan hedef testler: advise, crew_proposal, plan_capacity, live_plans,
  live_plans_review, commands, desktop_core/service/ui_guard, crew, crew_flow, effort_policy,
  provider_limits, core_fixes, copy_guard, architecture.
- Yeni modüller ve yeni testler için `ruff check`, `ruff format --check`, `pyright` temiz.
  Depo genelinde `pyright` mevcut taban hatalarını da raporlar; bu PR'ın dokunduğu yeni
  satırlarda hata kalmadı.
