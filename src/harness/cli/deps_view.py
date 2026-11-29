"""`/deps` tablosu ve açılış notu: bağımlılık raporlarını okunur metne çevirir."""

from harness.core.dependency_lookup import Report
from harness.tools.base import short

# Dikkat sırası: en üstte güvenlik açığı, sonra büyük güncelleme…
_ORDER = {
    "büyük": 1,
    "küçük": 2,
    "yama": 3,
    "kilit yok": 4,
    "katalogda yok": 5,
    "bilinmiyor": 6,
    "ileride": 7,
    "güncel": 8,
}
_LABEL = {
    "büyük": "büyük güncelleme",
    "küçük": "küçük güncelleme",
    "yama": "yama",
    "kilit yok": "kurulu sürüm bilinmiyor",
    "katalogda yok": "katalogda yok",
    "bilinmiyor": "sorulamadı",
    "ileride": "kurulu > son",
    "güncel": "güncel",
}


def _unused(report: Report) -> bool:
    return report.used_in == 0 and report.dependency.group == "çalışma"


def _rank(report: Report) -> tuple[int, str]:
    return (
        0 if report.advisories else _ORDER.get(report.status, 9),
        report.dependency.name.lower(),
    )


def deps_table(
    reports: list[Report], unparsed: list[str], errors: list[str], network: str | None
) -> str:
    risky = [r for r in reports if r.advisories]
    updates = [r for r in reports if r.status in {"büyük", "küçük", "yama"}]
    major = sum(r.status == "büyük" for r in updates)
    unused = [r for r in reports if _unused(r)]
    missing = [r for r in reports if r.status == "katalogda yok"]
    head = [
        f"**{len(reports)} bağımlılık** · {len(risky)} güvenlik açığı · "
        f"{len(updates)} güncelleme ({major} büyük) · {len(unused)} kullanılmıyor olabilir"
    ]
    if network:
        head.append(f"⚠ {network}; önbellekte olmayanlar 'sorulamadı'.")
    rows = [
        "| Paket | Ne işe yarar | Kullanım | Kurulu | Son | Durum |",
        "|---|---|---|---|---|---|",
    ]
    for r in sorted(reports, key=_rank):
        dep = r.dependency
        status = _LABEL.get(r.status, r.status)
        if r.advisories:
            worst = r.advisories[0]
            fix = f", {worst.fixed} düzeltir" if worst.fixed else ""
            status = f"**{len(r.advisories)} açık** ({worst.severity.lower()}{fix}) · {status}"
        if r.deprecated:
            status += f" · {r.deprecated}"
        used = "—" if r.used_in is None else ("**0**" if _unused(r) else str(r.used_in))
        group = "" if dep.group == "çalışma" else f" _{dep.group}_"
        rows.append(
            f"| `{dep.name}`{group} | {short(r.description, 60) or '—'} | {used} | "
            f"{dep.installed or (dep.declared or '—')} | {r.latest or '—'} | {status} |"
        )
    foot: list[str] = []
    for r in risky:
        for a in r.advisories:
            ids = ", ".join(a.ids[:2])
            foot.append(
                f"- `{r.dependency.name}` {r.dependency.installed}: {a.title} ({ids}) {a.url}"
            )
    if unused:
        foot.append(
            "Kullanım = projede import eden dosya sayısı (Python, JS/TS). **0**: import "
            "bulunamadı, kaldırılabilir olabilir (CLI aracı ya da eklentiyse normal)."
        )
    if missing:
        foot.append(
            f"Katalogda olmayan {len(missing)} paket (ör. özel depo): sürümü model araştırabilir."
        )
    if unparsed:
        foot.append(f"Okunamayan bağımlılık dosyaları (model okumalı): {', '.join(unparsed)}")
    if errors:
        foot.append("Bozuk dosyalar: " + "; ".join(errors))
    foot.append(
        "Kaynak: dosyalar + kilitler (kurulu), ecosyste.ms (son sürüm, açıklama, açıklar; 1 gün "
        "önbellek). Taze sorgu: `/deps yenile`."
    )
    return "\n\n".join(["\n".join(head), "\n".join(rows), "\n".join(foot)])


def deps_notice(reports: list[Report]) -> str | None:
    risky = sum(bool(r.advisories) for r in reports)
    major = sum(r.status == "büyük" for r in reports)
    if not risky and not major:
        return None
    parts = ([f"{risky} bağımlılıkta güvenlik açığı"] if risky else []) + (
        [f"{major} büyük güncelleme"] if major else []
    )
    return " · ".join(parts) + " · ayrıntı: /deps"
