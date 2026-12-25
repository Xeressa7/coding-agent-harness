"""Çıktı sınırı: uzun araç sonucunun ortasını keser (anatomi katmanı `output_limit`).

Sonuç geçmişe EKLENİRKEN bir kez kesilir; kesildiyse ajan `HarnessIntervened`
yazar ve aracın tam çıktısını `ToolFinished.full_content`'te saklar. Böylece
modelin gördüğü (kayıttaki `result`) ile aracın döndürdüğü ayrı ayrı görünür.

Sınır bilerek geniştir: read_file kendi bütçesiyle (satır/karakter) sonucunu
zaten bu sınırın altında tutar; kesme ancak dev bash çıktısı gibi durumlarda
çalışır. Önceki sürüm her sonucu 2.000 + 2.000 karaktere sessizce kesiyordu ve
modeli aynı dosyayı çakışan aralıklarla tekrar okumaya itiyordu.

`output_spill` katmanı ortayı atmaz: tam çıktıyı `.openhood/tool-output/<call_id>.txt`
dosyasına yazar, modele baş + son + dosya yolu verir; model gerekirse dosyayı aralıkla okur.
"""

import re
from pathlib import Path

from openhood.core import secure_fs

# ~7k tokens. read_file's budget (tools/read_file.py) stays below it: a read is never cut.
OUTPUT_LIMIT_CHARS = 24_000
SPILL_KEEP_CHARS = 6_000  # `output_spill`: modele giden baş ve son parçanın her biri
SPILL_DIR = Path(".openhood") / "tool-output"


def grouped(number: int) -> str:
    return f"{number:,}".replace(",", ".")


def count(number: int) -> str:
    """Number for text the model reads: 24,000."""
    return f"{number:,}"


def limit_output(text: str, limit: int = OUTPUT_LIMIT_CHARS) -> str | None:
    """Sınırı aşan metnin baş ve sonunu tutar, ortayı atar; sığıyorsa None.

    Modele kesildiği ve ne kadar atıldığı söylenir, tahmin ettirilmez.
    """
    if len(text) <= limit:
        return None
    head = text[: limit // 2]
    tail = text[-(limit // 2) :]
    omitted = len(text) - len(head) - len(tail)
    note = (
        f"[harness: output was {count(len(text))} characters; the middle {count(omitted)} "
        "characters were dropped. Ask again with a narrower range or filter if you need them.]"
    )
    return f"{head}\n\n{note}\n\n{tail}"


def _kept_parts(text: str, keep: int) -> tuple[str, str]:
    """The first and last `keep` characters, rounded inward to whole lines (a lone giant line
    stays as cut)."""
    end = keep
    if text[end - 1] != "\n" and text[end] != "\n":  # the head ends mid-line
        newline = text.rfind("\n", 0, end)
        if newline > 0:
            end = newline + 1
    start = len(text) - keep
    if text[start - 1] != "\n":  # the tail starts mid-line
        newline = text.find("\n", start)
        if newline != -1 and newline + 1 < len(text):
            start = newline + 1
    return text[:end], text[start:]


def spill_output(
    text: str, root: Path, call_id: str, limit: int = OUTPUT_LIMIT_CHARS
) -> str | None:
    """Sınırı aşan çıktıyı dosyaya yazar, modele baş + son + yol verir; sığıyorsa None.

    Klasör kendi `.gitignore`'unu (`*`) taşır: kullanıcının deposu kirlenmez. Yazılamazsa
    OSError çıkar; çağıran ortayı kesmeye döner. Yol bileşenleri dir_fd + O_NOFOLLOW ile
    açılır (POSIX): araya giren bir symlink yazımı kök dışına taşıyamaz.
    """
    if len(text) <= limit:
        return None
    ignore = SPILL_DIR / ".gitignore"
    try:
        secure_fs.write_text(root, ignore, "*\n", exclusive=True, mkdirs=True)
    except FileExistsError:
        if not secure_fs.is_regular(root, ignore):
            raise OSError(f"refusing non-regular file: {root / ignore}") from None
    path = SPILL_DIR / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', call_id) or 'call'}.txt"
    secure_fs.write_text(root, path, text, mkdirs=True)
    shown = path.as_posix()
    head, tail = _kept_parts(text, SPILL_KEEP_CHARS)
    omitted = len(text) - len(head) - len(tail)
    note = (
        f"[harness: output was {count(len(text))} characters; the first and last "
        f"{count(SPILL_KEEP_CHARS)} are shown, the middle {count(omitted)} were skipped. The "
        f"whole output is in `{shown}`: read a range with read_file (start_line/end_line) or "
        "grep it with bash.]"
    )
    return f"{head}\n\n{note}\n\n{tail}"
