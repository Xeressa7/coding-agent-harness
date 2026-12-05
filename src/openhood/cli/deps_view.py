"""`/deps` görünümleri ve açılış notu: bağımlılık raporlarını okunur metne çevirir.

Varsayılan görünüm bölümlü özet (`deps_summary`), `/deps all` tam tablo (`deps_table`),
`/deps <ad>` tek paketin ayrıntısı (`deps_detail`).
"""

import re
from collections import defaultdict
from difflib import get_close_matches

from openhood.core.dependencies import compare
from openhood.core.dependency_lookup import Advisory, Report
from openhood.tools.base import short

SECTION_ROWS = 5  # rows shown per summary section; the rest folds into "+N daha"

# Dikkat sırası: en üstte güvenlik açığı, sonra büyük güncelleme…
_ORDER = {
    "major": 1,
    "minor": 2,
    "patch": 3,
    "unlocked": 4,
    "not-found": 5,
    "unknown": 6,
    "ahead": 7,
    "current": 8,
}
_LABEL = {
    "major": "büyük güncelleme",
    "minor": "küçük güncelleme",
    "patch": "yama",
    "unlocked": "kurulu sürüm bilinmiyor",
    "not-found": "katalogda yok",
    "unknown": "sorulamadı",
    "ahead": "kurulu > son",
    "current": "güncel",
}
_GROUP = {"dev": "geliştirme", "indirect": "dolaylı", "tooling": "araç"}
_SEVERITY = {"critical": "kritik", "high": "yüksek", "moderate": "orta", "medium": "orta"}
_SEVERITY_RANK = {"critical": 4, "high": 3, "moderate": 2, "medium": 2, "low": 1}
_ADVICE = (
    "Kaynak: dosyalar, kilitler, ecosyste.ms (1 gün önbellek) · `/deps all` tam liste · "
    "`/deps <ad>` paket · `/deps refresh` taze sorgu"
)


def _unused(report: Report) -> bool:
    return report.used_in == 0 and report.dependency.group == "runtime"


def _rank(report: Report) -> tuple[int, str]:
    return (
        0 if report.advisories else _ORDER.get(report.status, 9),
        report.dependency.name.lower(),
    )


def _severity_text(advisory: Advisory) -> str:
    key = advisory.severity.lower()
    return _SEVERITY.get(key, key or "önem bilinmiyor")


def _severity_rank(advisory: Advisory) -> int:
    return _SEVERITY_RANK.get(advisory.severity.lower(), 0)


def _worst(report: Report) -> Advisory:
    return max(report.advisories, key=_severity_rank)


def _fixed_version(report: Report) -> str:
    """Highest first-patched version among the advisories (upgrading there clears them all)."""
    best = ""
    for advisory in report.advisories:
        if advisory.fixed and (not best or compare(advisory.fixed, best) > 0):
            best = advisory.fixed
    return best


def _by_risk(report: Report) -> tuple[int, int, str]:
    return (-_severity_rank(_worst(report)), *_runtime_first(report))


def _runtime_first(report: Report) -> tuple[int, str]:
    return (0 if report.dependency.group == "runtime" else 1, report.dependency.name.lower())


def _name_cell(report: Report) -> str:
    dep = report.dependency
    group = f" _{_GROUP[dep.group]}_" if dep.group in _GROUP else ""
    return f"`{dep.name}`{group}"


def _more(total: int) -> str:
    return f"… +{total - SECTION_ROWS} daha" if total > SECTION_ROWS else ""


def _table(headers: list[str], rows: list[list[str]], total: int) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    table = "\n".join(lines)
    return f"{table}\n\n{_more(total)}" if total > SECTION_ROWS else table


def _names(reports: list[Report]) -> str:
    shown = ", ".join(f"`{r.dependency.name}`" for r in reports[:SECTION_ROWS])
    return f"{shown} {_more(len(reports))}" if len(reports) > SECTION_ROWS else shown


def _files(paths: list[str]) -> str:
    shown = ", ".join(f"`{p}`" for p in paths[:3])
    return f"{shown} … +{len(paths) - 3} daha" if len(paths) > 3 else shown


def _risky_section(risky: list[Report]) -> str:
    rows: list[list[str]] = []
    for r in sorted(risky, key=_by_risk)[:SECTION_ROWS]:
        fixed = _fixed_version(r)
        installed = r.dependency.installed or "—"
        rows.append(
            [
                _name_cell(r),
                f"{installed} → {fixed}" if fixed else installed,
                _severity_text(_worst(r)),
                f"{len(r.advisories)} açık",
            ]
        )
    table = _table(["Paket", "Kurulu → düzeltme", "Önem", "Açık"], rows, len(risky))
    return f"### Güvenlik açığı ({len(risky)})\n\n{table}"


def _major_section(major: list[Report]) -> str:
    runtime = sum(r.dependency.group == "runtime" for r in major)
    note = f" — çalışma zamanı {runtime}" if 0 < runtime < len(major) else ""
    rows = [
        [_name_cell(r), r.dependency.installed or "—", r.latest or "—"]
        for r in sorted(major, key=_runtime_first)[:SECTION_ROWS]
    ]
    table = _table(["Paket", "Kurulu", "Son"], rows, len(major))
    return f"### Büyük güncelleme ({len(major)}){note}\n\n{table}"


def _unused_section(unused: list[Report]) -> str:
    listing = "\n".join(f"- `{r.dependency.name}`" for r in unused[:SECTION_ROWS])
    more = f"\n\n{_more(len(unused))}" if len(unused) > SECTION_ROWS else ""
    return (
        f"### Kullanılmıyor olabilir ({len(unused)})\n\n{listing}{more}\n\n"
        "Hiçbir dosya import etmiyor; CLI aracı ya da eklentiyse normal."
    )


def _count_line(reports: list[Report]) -> str:
    count = {status: sum(r.status == status for r in reports) for status in _LABEL}
    parts = [
        ("Küçük/yama", count["minor"] + count["patch"]),
        ("güncel", count["current"] + count["ahead"]),
        ("kurulu sürüm bilinmiyor", count["unlocked"]),
        ("sorulamadı", count["unknown"]),
    ]
    line = " · ".join(f"{label} {n}" for label, n in parts if n)
    return line[:1].upper() + line[1:]


def _unique(reports: list[Report]) -> list[Report]:
    """One report per package version: monorepos list the same package in many files."""
    seen: set[tuple[str, str | None]] = set()
    unique: list[Report] = []
    for r in sorted(reports, key=_runtime_first):  # the runtime entry represents the package
        key = (r.dependency.purl, r.dependency.installed)
        if key not in seen:
            seen.add(key)
            unique.append(r)
    return unique


def deps_summary(
    reports: list[Report], unparsed: list[str], errors: list[str], network: str | None
) -> str:
    """Varsayılan `/deps`: dikkat sırasıyla küçük bölümler; ayrıntı `/deps all`, `/deps <ad>`."""
    reports = _unique(reports)
    risky = [r for r in reports if r.advisories]
    major = [r for r in reports if r.status == "major"]
    updates = sum(r.status in {"major", "minor", "patch"} for r in reports)
    unused = sorted((r for r in reports if _unused(r)), key=_runtime_first)
    missing = sorted((r for r in reports if r.status == "not-found"), key=_runtime_first)
    security = f"{len(risky)} pakette güvenlik açığı" if risky else "güvenlik açığı yok"
    head = f"**{len(reports)} bağımlılık** · {security} · {updates} güncelleme ({len(major)} büyük)"
    blocks = [head]
    if network:
        blocks.append(f"⚠ {network}; önbellekte olmayanlar 'sorulamadı'.")
    if risky:
        blocks.append(_risky_section(risky))
    if major:
        blocks.append(_major_section(major))
    if unused:
        blocks.append(_unused_section(unused))
    if missing:
        blocks.append(f"Katalogda yok ({len(missing)}): {_names(missing)}")
    if unparsed:
        blocks.append(f"Okunamayan bağımlılık dosyaları (model okumalı): {_files(unparsed)}")
    if errors:
        broken = [e.split(":")[0] for e in errors]
        blocks.append(f"Bozuk dosyalar ({len(errors)}): {_files(broken)}")
    counts = _count_line(reports)
    if counts:
        blocks.append(counts)
    blocks.append(_ADVICE)
    return "\n\n".join(blocks)


def _canon(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def deps_detail(reports: list[Report], query: str) -> str:
    """Tek paketin her şeyi; bulunamazsa yakın adlar."""
    wanted = _canon(query)
    matches = [r for r in reports if _canon(r.dependency.name) == wanted]
    matches = matches or [r for r in reports if _canon(r.dependency.name).endswith(f"/{wanted}")]
    if not matches:
        names = sorted({r.dependency.name for r in reports})
        close = [n for n in names if wanted in _canon(n)]
        close += [n for n in get_close_matches(query, names, n=5, cutoff=0.6) if n not in close]
        hint = f" Yakın adlar: {', '.join(f'`{n}`' for n in close[:5])}." if close else ""
        return f"`{query}` adlı bağımlılık yok.{hint} Tam liste: `/deps all`"
    by_purl: dict[str, list[Report]] = defaultdict(list)
    for r in matches:
        by_purl[r.dependency.purl].append(r)
    return "\n\n".join(_detail_block(group) for group in by_purl.values())


def _used_text(report: Report) -> str:
    if report.used_in is None:
        return "sayılmadı"
    if _unused(report):
        return "**0** dosya (kaldırılabilir olabilir; CLI aracı ya da eklentiyse normal)"
    return f"{report.used_in} dosya import ediyor"


def _detail_block(group: list[Report]) -> str:
    first = group[0]
    lines = [f"### `{first.dependency.name}` · {first.dependency.ecosystem}"]
    if first.description:
        lines.append(first.description)
    facts = [f"**Son sürüm:** {first.latest or '—'}", f"**Kullanım:** {_used_text(first)}"]
    if first.deprecated:
        facts.append(f"**Kaynağın durumu:** {first.deprecated}")
    lines.append(" · ".join(facts))
    places = [
        f"- `{r.dependency.manifest or '—'}` · {_GROUP.get(r.dependency.group, 'çalışma zamanı')}"
        f" · tanımlı {r.dependency.declared or '—'} · kurulu {r.dependency.installed or '—'}"
        f" · {_LABEL.get(r.status, r.status)}"
        for r in group
    ]
    lines.append("**Bulunduğu dosyalar**\n\n" + "\n".join(places))
    seen: set[tuple[str, tuple[str, ...]]] = set()
    advisories: list[Advisory] = []
    for r in group:
        for a in r.advisories:
            if (a.title, a.ids) not in seen:
                seen.add((a.title, a.ids))
                advisories.append(a)
    if advisories:
        rows: list[str] = []
        for a in sorted(advisories, key=lambda a: -_severity_rank(a)):
            ids = f" ({', '.join(a.ids[:2])})" if a.ids else ""
            fix = f" · {a.fixed} düzeltir" if a.fixed else ""
            rows.append(f"- **{_severity_text(a)}** · {a.title}{ids}{fix} · {a.url}")
        lines.append(f"**Güvenlik açıkları ({len(advisories)})**\n\n" + "\n".join(rows))
    return "\n\n".join(lines)


def deps_table(
    reports: list[Report], unparsed: list[str], errors: list[str], network: str | None
) -> str:
    risky = [r for r in reports if r.advisories]
    updates = [r for r in reports if r.status in {"major", "minor", "patch"}]
    major = sum(r.status == "major" for r in updates)
    unused = [r for r in reports if _unused(r)]
    missing = [r for r in reports if r.status == "not-found"]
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
            worst = _worst(r)
            fix = f", {worst.fixed} düzeltir" if worst.fixed else ""
            status = f"**{len(r.advisories)} açık** ({_severity_text(worst)}{fix}) · {status}"
        if r.deprecated:
            status += f" · {r.deprecated}"
        used = "—" if r.used_in is None else ("**0**" if _unused(r) else str(r.used_in))
        group = f" _{_GROUP[dep.group]}_" if dep.group in _GROUP else ""
        rows.append(
            f"| `{dep.name}`{group} | {short(r.description, 60) or '—'} | {used} | "
            f"{dep.installed or (dep.declared or '—')} | {r.latest or '—'} | {status} |"
        )
    foot: list[str] = []
    for r in sorted(risky, key=_by_risk):
        worst = _worst(r)
        ids = f" ({', '.join(worst.ids[:2])})" if worst.ids else ""
        more = f" · +{len(r.advisories) - 1} açık daha" if len(r.advisories) > 1 else ""
        foot.append(
            f"- `{r.dependency.name}` {r.dependency.installed}: {worst.title}{ids}{more} · "
            f"`/deps {r.dependency.name}`"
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
        "önbellek). Taze sorgu: `/deps refresh`."
    )
    return "\n\n".join(["\n".join(head), "\n".join(rows), "\n".join(foot)])


def deps_notice(reports: list[Report]) -> str | None:
    risky = sum(bool(r.advisories) for r in reports)
    major = sum(r.status == "major" for r in reports)
    if not risky and not major:
        return None
    parts = ([f"{risky} bağımlılıkta güvenlik açığı"] if risky else []) + (
        [f"{major} büyük güncelleme"] if major else []
    )
    return " · ".join(parts) + " · ayrıntı: /deps"
