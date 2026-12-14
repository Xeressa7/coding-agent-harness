"""SWE-bench Lite'tan küçük bir alt küme çeker, instances.jsonl'e yazar.

Kullanım: uv run --with datasets python research_notes/swebench_spike/fetch_subset.py
"""

import json
from pathlib import Path

from datasets import load_dataset

OUT = Path(__file__).parent / "instances.jsonl"
N = 8

ds = load_dataset("princeton-nlp/SWE-bench_Lite", split="test")

with OUT.open("w", encoding="utf-8") as f:
    for row in ds.select(range(N)):
        f.write(json.dumps(dict(row), ensure_ascii=False) + "\n")

print(f"{N} görev yazıldı -> {OUT}")
for row in ds.select(range(N)):
    print(" -", row["instance_id"], "·", row["repo"])
