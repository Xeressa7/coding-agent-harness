# API ve önbellek JSON'u tipsiz gelir; alanlar okunurken sınanır. Bu dosyada yalnız "bilinmeyen
# tip" denetimleri kapalı.
# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false
# pyright: reportUnknownArgumentType=false
"""Bağımlılıkların güncelliği, açıklaması ve bilinen güvenlik açıkları (ecosyste.ms).

ecosyste.ms 70'ten fazla paket kaynağını tek API'de toplar; paket adresiyle (purl) toplu sorgu
yapılır, anahtar gerekmez (anonim sınır saatte 5000 istek). Giden yalnız paket adlarıdır; kod ya
da dosya içeriği gitmez. Sonuç bir gün önbellekte kalır; ağ yoksa durum "unknown" olur, yanlış
uyarı verilmez.

Bildirimler (advisories) paketin bütün geçmiş açıklarıdır; yalnız kurulu sürümü kapsayan, geri
çekilmemiş olanlar uyarı sayılır (`in_range`).

Kullanım sayımı (`usage`): Python ve JS/TS dosyalarındaki import'lar kesin sayılır; dağıtım adı
→ import adı eşlemesi projenin `.venv`'indeki kayıtlardan okunur, yoksa ad dönüşümü ve küçük bir
bilinen-adlar tablosu. Diğer ekosistemlerde sayım yapılmaz ("—"), tahmin edilmez.
"""

import ast
import asyncio
import json
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from openhood.core.dependencies import (
    SKIP_DIRS,
    Dependency,
    Scan,
    compare,
    gap,
    in_range,
    is_prerelease,
)
from openhood.environments import links

API = "https://packages.ecosyste.ms/api/v1"
# ecosyste.ms varsayılan istemci adını reddeder; kim olduğumuzu söyleriz (kişisel bilgi yok).
USER_AGENT = "openhood-deps/0.1 (Openhood coding agent; dependency checker)"
CACHE_PATH = Path.home() / ".openhood" / "cache" / "packages.json"
CACHE_MAX_AGE = 24 * 3600
BATCH = 50
CONCURRENCY = 4  # parallel bulk_lookup requests
TIMEOUT = 30.0
_KEEP = (
    "name",
    "description",
    "latest_release_number",
    "latest_release_published_at",
    "status",
    "licenses",
    "repository_url",
    "registry_url",
    "version_numbers_url",
)
# Dağıtım adı import adından farklı olan yaygın paketler (.venv yoksa kullanılır).
KNOWN_IMPORTS = {
    "pyyaml": "yaml",
    "pyjwt": "jwt",
    "pillow": "PIL",
    "beautifulsoup4": "bs4",
    "scikit-learn": "sklearn",
    "opencv-python": "cv2",
    "python-dateutil": "dateutil",
    "pyscard": "smartcard",
    "websocket-client": "websocket",
    "protobuf": "google",
    "python-dotenv": "dotenv",
    "attrs": "attr",
    "pymysql": "pymysql",
    "psycopg2-binary": "psycopg2",
    "import-linter": "importlinter",
    "msgpack-python": "msgpack",
    "pyserial": "serial",
}


@dataclass(frozen=True)
class Advisory:
    title: str
    severity: str
    ids: tuple[str, ...]
    fixed: str  # ilk düzeltilmiş sürüm ("" bilinmiyor)
    url: str


@dataclass
class Report:
    """Bir bağımlılığın bütün bilgisi; tablo satırı."""

    dependency: Dependency
    description: str = ""
    latest: str | None = None
    status: str = (
        "unknown"  # current | patch | minor | major | ahead | unknown | unlocked | not-found
    )
    advisories: list[Advisory] = field(default_factory=lambda: list[Advisory]())
    deprecated: str = ""  # kaynağın bildirdiği durum (deprecated, removed…)
    used_in: int | None = None  # kaç dosya import ediyor; None: sayılmadı
    found: bool = True  # katalogda bulundu mu


# ------------------------------------------------------------------------------ önbellek


def _read_cache(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_cache(path: Path, cache: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass  # önbellek yazılamazsa sonraki sefer yeniden sorulur


def _slim(package: dict[str, Any]) -> dict[str, Any]:
    slim = {key: package.get(key) for key in _KEEP}
    slim["advisories"] = [
        {
            "title": a.get("title") or "",
            "severity": a.get("severity") or "",
            "ids": a.get("identifiers") or [],
            "url": a.get("url") or a.get("html_url") or "",
            "withdrawn": bool(a.get("withdrawn_at")),
            "packages": [
                {"purl": p.get("purl", ""), "versions": p.get("versions") or []}
                for p in a.get("packages") or []
            ],
        }
        for a in package.get("advisories") or []
    ]
    return slim


async def _stable_latest(http: httpx.AsyncClient, url: str) -> str | None:
    """`latest_release_number` ön sürümse (Docker'da olur) en yüksek kararlı sürüm."""
    try:
        response = await http.get(url)
        response.raise_for_status()
        versions = [v for v in response.json() if isinstance(v, str) and not is_prerelease(v)]
    except (httpx.HTTPError, ValueError):
        return None
    best: str | None = None
    for version in versions:
        if best is None or compare(version, best) > 0:
            best = version
    return best


async def fetch(
    purls: Iterable[str],
    http: httpx.AsyncClient,
    *,
    cache_path: Path | None = None,
    refresh: bool = False,
    offline: bool = False,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[dict[str, dict[str, Any] | None], str | None]:
    """purl → paket bilgisi (None: katalogda yok). İkinci değer: ağ hatası (varsa).

    on_progress: adım metni; yalnız ağa çıkılırken, olay döngüsü içinden çağrılır.
    """
    cache_path = cache_path or CACHE_PATH
    wanted = sorted(set(purls))
    cache = _read_cache(cache_path)
    now = time.time()
    result: dict[str, dict[str, Any] | None] = {}
    missing: list[str] = []
    for purl in wanted:
        entry = cache.get(purl)
        fresh = isinstance(entry, dict) and now - float(entry.get("at", 0)) < CACHE_MAX_AGE
        if entry is not None and (offline or (fresh and not refresh)):
            result[purl] = entry.get("data")
        else:
            missing.append(purl)
    if offline or not missing:
        return result, None
    error: str | None = None
    batches = [missing[start : start + BATCH] for start in range(0, len(missing), BATCH)]
    gate = asyncio.Semaphore(CONCURRENCY)
    done = 0

    def report_progress() -> None:
        if on_progress is not None:
            on_progress(f"ecosyste.ms soruluyor · {done}/{len(batches)} parti")

    async def lookup(batch: list[str]) -> None:
        nonlocal error, done
        async with gate:
            if error:
                return  # an earlier batch failed; the network is down, stop asking
            try:
                response = await http.post(f"{API}/packages/bulk_lookup", json={"purls": batch})
                response.raise_for_status()
                packages = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                error = error or f"ecosyste.ms'e ulaşılamadı: {type(exc).__name__}"
                return
            by_purl = {_norm(p.get("purl", "")): p for p in packages if isinstance(p, dict)}
            for purl in batch:
                package = by_purl.get(_norm(purl))
                data = _slim(package) if package else None
                if (
                    data
                    and data.get("latest_release_number")
                    and is_prerelease(str(data["latest_release_number"]))
                    and data.get("version_numbers_url")
                ):
                    data["latest_release_number"] = (
                        await _stable_latest(http, str(data["version_numbers_url"]))
                        or data["latest_release_number"]
                    )
                result[purl] = data
                cache[purl] = {"at": now, "data": data}
            done += 1
            report_progress()

    report_progress()
    await asyncio.gather(*(lookup(batch) for batch in batches))
    _write_cache(cache_path, cache)
    return result, error


def _norm(purl: str) -> str:
    return purl.lower().replace("%40", "@")


# ------------------------------------------------------------------------------ kullanım


def _import_names(root: Path) -> dict[str, str]:
    """`.venv` kayıtlarından dağıtım adı → üst düzey import adı (küçük harf)."""
    found: dict[str, str] = {}
    for site in root.glob(".venv/lib/python*/site-packages"):
        for info in site.glob("*.dist-info"):
            dist = re.sub(r"[-_.]+", "-", info.name.rsplit("-", 1)[0]).lower()
            top = info / "top_level.txt"
            names: list[str] = []
            if top.is_file():
                names = top.read_text(encoding="utf-8").split()
            elif (info / "RECORD").is_file():
                for line in (info / "RECORD").read_text(encoding="utf-8").splitlines():
                    head = line.split(",")[0].split("/")[0]
                    if head and not head.endswith((".dist-info", ".pth")) and head != "..":
                        names.append(head.removesuffix(".py"))
            if names:
                found[dist] = names[0].lower()
    return found


def _source_files(root: Path, suffixes: tuple[str, ...]) -> Iterable[Path]:
    for folder, dirs, files in links.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for path in (folder / name for name in files):
            if path.suffix in suffixes and path.is_file():
                yield path


def _python_imports(root: Path) -> Counter[str]:
    counts: Counter[str] = Counter()
    for path in _source_files(root, (".py",)):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except (SyntaxError, ValueError):
            continue
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names |= {a.name.split(".")[0].lower() for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names.add(node.module.split(".")[0].lower())
        counts.update(names)
    return counts


_JS_IMPORT = re.compile(
    r"""(?:import\s[^'"]*?from\s*|import\s*\(\s*|require\s*\(\s*|import\s+)['"]([^'"./][^'"]*)['"]"""
)


def _js_imports(root: Path) -> Counter[str]:
    counts: Counter[str] = Counter()
    suffixes = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte")
    for path in _source_files(root, suffixes):
        names: set[str] = set()
        for spec in _JS_IMPORT.findall(path.read_text(encoding="utf-8", errors="replace")):
            parts = spec.split("/")
            names.add("/".join(parts[:2]) if spec.startswith("@") else parts[0])
        counts.update(names)
    return counts


def usage(scan: Scan) -> dict[str, int]:
    """purl → import eden dosya sayısı; yalnız sayılabilen ekosistemler (pypi, npm)."""
    deps = scan.dependencies
    counts: dict[str, int] = {}
    if any(d.ecosystem == "pypi" for d in deps):
        imports = _python_imports(scan.root)
        mapping = _import_names(scan.root)
        for dep in (d for d in deps if d.ecosystem == "pypi"):
            dist = re.sub(r"[-_.]+", "-", dep.name).lower()
            module = mapping.get(dist) or KNOWN_IMPORTS.get(dist) or dist.replace("-", "_")
            counts[dep.purl] = imports.get(module.lower(), 0)
    if any(d.ecosystem == "npm" for d in deps):
        imports = _js_imports(scan.root)
        for dep in (d for d in deps if d.ecosystem == "npm"):
            if dep.name.startswith("@types/"):
                continue  # tip paketi import edilmez
            counts[dep.purl] = imports.get(dep.name, 0)
    return counts


# ------------------------------------------------------------------------------ rapor


def _advisories(dep: Dependency, data: dict[str, Any]) -> list[Advisory]:
    if not dep.installed:
        return []
    hits: list[Advisory] = []
    for item in data.get("advisories") or []:
        if item.get("withdrawn"):
            continue
        for package in item.get("packages") or []:
            if package.get("purl") and _norm(package["purl"]) != _norm(dep.purl):
                continue
            for version in package.get("versions") or []:
                spec = version.get("vulnerable_version_range") or ""
                if spec and in_range(dep.installed, spec):
                    ids = tuple(str(i) for i in item.get("ids") or [])
                    fixed = str(version.get("first_patched_version") or "")
                    hits.append(Advisory(item["title"], item["severity"], ids, fixed, item["url"]))
                    break
    return hits


def build_reports(
    scan: Scan, packages: dict[str, dict[str, Any] | None], used: dict[str, int]
) -> list[Report]:
    reports: list[Report] = []
    for dep in scan.dependencies:
        data = packages.get(dep.purl)
        report = Report(dep, used_in=used.get(dep.purl))
        if dep.purl not in packages:
            reports.append(report)  # sorulamadı (ağ yok, önbellekte de yok)
            continue
        if data is None:
            report.found = False
            report.status = "not-found"
            reports.append(report)
            continue
        report.description = " ".join(str(data.get("description") or "").split())
        report.latest = data.get("latest_release_number")
        report.deprecated = str(data.get("status") or "")
        if report.latest and dep.installed:
            report.status = gap(dep.installed, report.latest)
        elif report.latest:
            report.status = "unlocked"
        report.advisories = _advisories(dep, data)
        reports.append(report)
    return reports


async def check(
    scan: Scan,
    *,
    refresh: bool = False,
    offline: bool = False,
    cache_path: Path | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[list[Report], str | None]:
    """Taranan bağımlılıklar için rapor; ikinci değer ağ hatası (rapor yine döner)."""
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT},
        timeout=TIMEOUT,
        follow_redirects=True,
        transport=transport,
    ) as http:
        packages, error = await fetch(
            (d.purl for d in scan.dependencies),
            http,
            cache_path=cache_path,
            refresh=refresh,
            offline=offline,
            on_progress=on_progress,
        )
    if on_progress is not None:
        on_progress("Kullanım sayılıyor")
    used = await asyncio.to_thread(usage, scan)
    return build_reports(scan, packages, used), error
