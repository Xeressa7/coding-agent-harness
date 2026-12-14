"""run_instance.py'nin ürettiği *.patch dosyalarını swebench'in beklediği
predictions.jsonl biçimine toplar.

Kullanım: uv run python research_notes/swebench_spike/build_predictions.py
"""

import json
from pathlib import Path

HERE = Path(__file__).parent
MODEL_LABEL = "openhood-claude-sonnet-5-5"


def main() -> None:
    out = HERE / "predictions.jsonl"
    rows = []
    for patch_file in sorted(HERE.glob("*.patch")):
        instance_id = patch_file.stem
        patch = patch_file.read_text(encoding="utf-8")
        rows.append(
            {
                "instance_id": instance_id,
                "model_name_or_path": MODEL_LABEL,
                "model_patch": patch,
            }
        )
    with out.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"{len(rows)} tahmin yazıldı -> {out}")
    for row in rows:
        empty = " (BOŞ PATCH)" if not row["model_patch"].strip() else ""
        print(f" - {row['instance_id']}{empty}")


if __name__ == "__main__":
    main()
