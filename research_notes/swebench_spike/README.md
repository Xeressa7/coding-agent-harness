# SWE-bench Lite spike

Amaç: openhood'u "basit görevler" ötesinde, gerçek GitHub issue'larından oluşan
zor görevlerle test etmek. Bu klasör `openhood eval`'e henüz bağlı değil —
önce ayrı bir uçtan uca denemeyle sinyal almak için.

## Nasıl çalışır

1. `fetch_subset.py` — SWE-bench Lite'tan (`princeton-nlp/SWE-bench_Lite`, HuggingFace)
   küçük bir alt küme çeker, `instances.jsonl`'e yazar.
2. `run_instance.py <instance_id>` — o instance'ın reposunu bare clone eder,
   `base_commit`'te bir git worktree açar (bugünkü `subagent_worktrees`
   özelliğiyle aynı fikir, burada elle), openhood'u orada `-p` ile gerçek
   problem metniyle çalıştırır, sonucu `git diff` ile `<instance_id>.patch`
   olarak kaydeder.
3. `build_predictions.py` — üretilen `.patch` dosyalarını swebench'in beklediği
   `predictions.jsonl` biçimine toplar.
4. SWE-bench'in kendi Docker tabanlı değerlendirme harness'ı (`swebench` pip
   paketi) bu predictions dosyasını alıp her instance için doğru ortamı
   (bağımlılık sürümleri dahil) bir container'da kurar, gerçek testleri
   (`FAIL_TO_PASS`/`PASS_TO_PASS`) koşar — bu kısmı openhood'un kendi `_grade`
   fonksiyonu (düz pytest) yapamaz, çünkü SWE-bench'in environment'ı çok
   repo'ya özgü.

## Bağımlılıklar

Ana projeye eklenmedi — spike'ı kirletmemek için `uv run --with` ile geçici
kuruluyor:

```sh
uv run --with datasets python research_notes/swebench_spike/fetch_subset.py
uv run python research_notes/swebench_spike/run_instance.py <instance_id>
uv run python research_notes/swebench_spike/build_predictions.py
uv run --with swebench python -m swebench.harness.run_evaluation \
    --predictions_path research_notes/swebench_spike/predictions.jsonl \
    --max_workers 2 --run_id openhood-spike \
    --dataset_name princeton-nlp/SWE-bench_Lite
```

Son adım Docker Desktop'ın çalışır olmasını gerektirir (WSL2 motoru).

## Durum

Bu bir spike — sonuç gerçek olursa (bazı görevler geçerse) `openhood eval`
altyapısına (`core/evaluation.py`) nasıl bağlanacağı ayrı bir karar: muhtemelen
`run_task`'ın `_grade` fonksiyonuna, Docker tabanlı bir "swebench grader"
alternatifi eklemek gerekecek.
