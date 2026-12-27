# Dış biçimler (JSON/TOML/YAML/XML) tipsiz gelir; ayrıştırıcılar alanı okur, tipini sınar. Her
# satıra cast yerine bu dosyada yalnız "bilinmeyen tip" denetimleri kapalı.
# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false
# pyright: reportUnknownArgumentType=false, reportUnknownLambdaType=false
"""Bağımlılıkları tanır: hangi dosyada, hangi ekosistemde, hangi sürüm istenmiş ve kurulu.

Modelsiz ve ağsız. Ekosistemden bağımsız iki parça var:
- `MANIFESTS` tablosu: dosya adı → ayrıştırıcı. Yeni ekosistem = tabloya bir satır.
- Paket adresi (purl, `pkg:pypi/httpx`): ecosyste.ms ve güvenlik veritabanları her ekosistemi bu
  ortak adla tanır; sürüm sorgusu (core/dependency_lookup.py) yalnız bununla çalışır.

Tanınan ama ayrıştırıcısı olmayan dosyalar (`setup.py`, `build.sbt`…) `Scan.unparsed`'e düşer:
onları model okur (`/deps derin`), harness tahmin etmez.

Sürüm karşılaştırması ekosistemler arası ortak bir kurala dayanır (sayı parçaları sayıca,
harf parçaları ön sürüm sayılır); PEP 440 ya da semver'in her inceliğini değil, "kurulu sürüm son
sürümün kaç adım gerisinde" ve "güvenlik bildiriminin aralığında mı" sorularını cevaplar.
"""

import json
import re
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import yaml

from openhood.environments import links

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "vendor",
    "target",
    "build",
    "dist",
    "__pycache__",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "site-packages",
    ".gradle",
    ".dart_tool",
    "Pods",
    ".next",
    ".nuxt",
    "coverage",
    ".idea",
    ".vscode",
}
MAX_DEPTH = 5  # monorepo alt projeleri bulunur, derin örnek/test verisi taranmaz
# Bağımlılık taşıdığı bilinen ama ayrıştırıcısı olmayan dosyalar: model okur.
UNPARSED = {
    "setup.py",
    "setup.cfg",
    "build.sbt",
    "project.clj",
    "deps.edn",
    "stack.yaml",
    "CMakeLists.txt",
    "meson.build",
    "build.zig.zon",
    "Package.swift",
    "Podfile",
    "mix.exs",
    "DESCRIPTION",
    "conanfile.py",
    "WORKSPACE",
    "MODULE.bazel",
    "flake.nix",
}
UNPARSED_SUFFIXES = (".cabal", ".gemspec", ".nimble", ".rockspec", ".opam")


@dataclass(frozen=True)
class Dependency:
    name: str
    ecosystem: str  # purl türü: pypi, npm, cargo, golang, gem, composer, maven, nuget…
    declared: str = ""  # dosyada yazan aralık: "^1.2", ">=0.28", "" (sürümsüz)
    installed: str | None = None  # kilit dosyasından ya da kesin sabitlemeden
    manifest: str = ""  # proje köküne göre yol
    group: str = "runtime"  # runtime | dev | indirect | tooling (CI, imaj)
    installed_from: str = ""  # kurulu sürümün kaynağı: kilit dosyası adı ya da "pinned"

    @property
    def purl(self) -> str:
        return purl(self.ecosystem, self.name)


@dataclass
class Scan:
    root: Path
    dependencies: list[Dependency] = field(default_factory=lambda: list[Dependency]())
    manifests: list[str] = field(default_factory=lambda: list[str]())
    unparsed: list[str] = field(default_factory=lambda: list[str]())  # model okumalı
    errors: list[str] = field(default_factory=lambda: list[str]())  # bozuk dosyalar
    linked: list[str] = field(default_factory=lambda: list[str]())  # linked folders, not scanned


def purl(ecosystem: str, name: str) -> str:
    """Paket adresi; ad parçaları purl kuralına göre kodlanır (`@scope` → `%40scope`)."""
    if ecosystem == "pypi":
        name = re.sub(r"[-_.]+", "-", name).lower()
    if ecosystem == "maven" and ":" in name:
        name = name.replace(":", "/", 1)
    if ecosystem == "docker" and "/" not in name:
        name = f"library/{name}"
    parts = [quote(part, safe="") for part in name.split("/")]
    return f"pkg:{ecosystem}/{'/'.join(parts)}"


# ------------------------------------------------------------------------------ sürümler

_PRERELEASE = re.compile(
    r"(?i)(?:^|[\d.\-_+])(a|b|c|rc|alpha|beta|pre|preview|dev|snapshot|canary|next|nightly|m)"
    r"\.?\d*(?:$|[.\-_+])"
)


def is_prerelease(version: str) -> bool:
    return bool(_PRERELEASE.search(version.strip().lstrip("vV")))


def _split(version: str) -> tuple[tuple[int, ...], str]:
    """`v1.2.0rc1+abc` → ((1, 2), "rc1"): sondaki sıfırlar atılır, `+…` derleme etiketi atılır."""
    text = version.strip().lstrip("vV=~^ ").split("+", 1)[0]
    match = re.match(r"(\d+(?:\.\d+)*)(.*)$", text)
    if match is None:
        return (), text.lower()
    release = [int(n) for n in match.group(1).split(".")]
    while release and release[-1] == 0:
        release.pop()
    return tuple(release), match.group(2).lstrip(".-_").lower()


def _suffix_key(suffix: str) -> tuple[tuple[int, Any], ...]:
    return tuple((1, int(t)) if t.isdigit() else (0, t) for t in re.findall(r"\d+|[a-z]+", suffix))


def compare(a: str, b: str) -> int:
    """-1, 0, 1. Önce sürüm sayıları; eşitse ön sürüm (rc, beta…) ekisizden küçük, diğer ekler
    (post, -slim, -jre) büyüktür."""
    (ra, sa), (rb, sb) = _split(a), _split(b)
    if ra != rb:
        return -1 if ra < rb else 1
    if sa == sb:
        return 0
    pa, pb = bool(sa) and is_prerelease("0" + sa), bool(sb) and is_prerelease("0" + sb)
    if pa != pb:
        return -1 if pa else 1
    if not sa or not sb:  # ikisi de ön sürüm değil: ekli olan (post) büyük
        return -1 if not sa else 1
    ka, kb = _suffix_key(sa), _suffix_key(sb)
    return 0 if ka == kb else (-1 if ka < kb else 1)


def numbers(version: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", version.lstrip("vV").split("+")[0])[:3]]


def gap(installed: str, latest: str) -> str:
    """Kurulu sürüm son sürümün ne kadar gerisinde: güncel, yama, küçük, büyük (ya da ileride)."""
    order = compare(installed, latest)
    if order >= 0:
        return "current" if order == 0 else "ahead"
    a, b = numbers(installed) + [0, 0, 0], numbers(latest) + [0, 0, 0]
    if a[0] != b[0]:
        return "major"
    return "minor" if a[1] != b[1] else "patch"


def in_range(version: str, spec: str) -> bool:
    """GitHub bildirim aralığı (`>= 5.1, < 5.2`, `= 1.0`, `< 2 || >= 4`) bu sürümü kapsıyor mu?

    `||` alternatiflere böler; her alternatifteki `,` koşulları birlikte (VE) aranır. Boş
    alternatifler yok sayılır ve hiçbir geçerli koşul yoksa eşleşmez; desteklenmeyen operatörler
    (`!=`, `~`, `^`) de eşleşmez."""
    for alternative in re.split(r"\s*\|\|\s*", spec.strip()):
        if not alternative.strip():
            continue
        if _in_range_and(version, alternative):
            return True
    return False


_RANGE_OPS: dict[str, Callable[[int], bool]] = {
    ">=": lambda order: order >= 0,
    ">": lambda order: order > 0,
    "<=": lambda order: order <= 0,
    "<": lambda order: order < 0,
    "=": lambda order: order == 0,
    "==": lambda order: order == 0,
}


def _in_range_and(version: str, alternative: str) -> bool:
    clauses = [clause.strip() for clause in re.split(r"\s*,\s*", alternative.strip())]
    clauses = [clause for clause in clauses if clause]
    if not clauses:
        return False
    for clause in clauses:
        match = re.match(r"^(>=|<=|!=|==|>|<|=|~=|\^|~)\s*(.+)$", clause)
        if match is not None:
            op, bound = match.group(1), match.group(2).strip()
        else:
            op, bound = "=", clause
        if not bound or op not in _RANGE_OPS:
            return False
        if not _RANGE_OPS[op](compare(version, bound)):
            return False
    return True


def _exact(spec: str, ecosystem: str) -> str | None:
    """Aralık tek bir sürüme sabitlenmişse o sürüm: `==1.2.3`, npm `1.2.3`, Go `v1.2.3`."""
    spec = spec.strip()
    if match := re.fullmatch(r"===?\s*([\w.\-+!]+)", spec):
        return match.group(1)
    bare_is_exact = ecosystem in {
        "npm",
        "golang",
        "composer",
        "pub",
        "nuget",
        "maven",
        "docker",
        "githubactions",
        "conda",
        "hex",
        "cocoapods",
    }
    if bare_is_exact and re.fullmatch(r"v?\d+(\.\d+)*([\-+.][\w.\-]+)?", spec):
        return spec
    return None


# ------------------------------------------------------------------------------ ayrıştırıcılar


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _toml(path: Path) -> Any:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


Parser = Callable[[Path, str], Iterator[Dependency]]


def _pep508(line: str) -> tuple[str, str] | None:
    line = line.split("#", 1)[0].split(";", 1)[0].strip()
    if not line or line.startswith(("-", "git+", "http:", "https:", "file:", ".")):
        return None
    match = re.match(r"^([A-Za-z0-9][\w.\-]*)(\[[^\]]*\])?\s*(.*)$", line)
    if match is None:
        return None
    spec = match.group(3).strip().strip("()")
    return match.group(1), spec


def _with_pin(dep: Dependency) -> Dependency:
    pinned = _exact(dep.declared, dep.ecosystem)
    return replace(dep, installed=pinned, installed_from="pinned") if pinned else dep


def parse_requirements(path: Path, rel: str) -> Iterator[Dependency]:
    group = "dev" if re.search(r"dev|test|lint|doc", path.name) else "runtime"
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if parsed := _pep508(line):
            yield _with_pin(Dependency(parsed[0], "pypi", parsed[1], manifest=rel, group=group))


def parse_pyproject(path: Path, rel: str) -> Iterator[Dependency]:
    data: Any = _toml(path)
    project = data.get("project", {})
    groups: list[tuple[str, list[Any]]] = [("runtime", project.get("dependencies", []))]
    for extra in project.get("optional-dependencies", {}).values():
        groups.append(("runtime", extra))
    for items in data.get("dependency-groups", {}).values():
        groups.append(("dev", items))
    groups.append(("dev", data.get("tool", {}).get("uv", {}).get("dev-dependencies", [])))
    seen: set[str] = set()
    for group, items in groups:
        for item in items:
            parsed = _pep508(item) if isinstance(item, str) else None
            if parsed and parsed[0].lower() not in seen:
                seen.add(parsed[0].lower())
                yield _with_pin(Dependency(parsed[0], "pypi", parsed[1], manifest=rel, group=group))
    poetry = data.get("tool", {}).get("poetry", {})
    tables = [("runtime", poetry.get("dependencies", {}))]
    tables.append(("dev", poetry.get("dev-dependencies", {})))
    for spec in poetry.get("group", {}).values():
        tables.append(("dev", spec.get("dependencies", {})))
    for group, table in tables:
        for name, value in table.items():
            if name.lower() == "python" or name.lower() in seen:
                continue
            spec = (
                value
                if isinstance(value, str)
                else value.get("version", "")
                if isinstance(value, dict)
                else ""
            )
            yield Dependency(name, "pypi", str(spec), manifest=rel, group=group)


def parse_pipfile(path: Path, rel: str) -> Iterator[Dependency]:
    data: Any = _toml(path)
    for key, group in (("packages", "runtime"), ("dev-packages", "dev")):
        for name, value in data.get(key, {}).items():
            spec = value if isinstance(value, str) else value.get("version", "")
            yield _with_pin(
                Dependency(name, "pypi", "" if spec == "*" else spec, manifest=rel, group=group)
            )


def parse_package_json(path: Path, rel: str) -> Iterator[Dependency]:
    data: Any = _json(path)
    for key, group in (
        ("dependencies", "runtime"),
        ("devDependencies", "dev"),
        ("peerDependencies", "runtime"),
        ("optionalDependencies", "runtime"),
    ):
        for name, spec in (data.get(key) or {}).items():
            if isinstance(spec, str) and not spec.startswith(
                ("file:", "link:", "workspace:", "git", "http")
            ):
                yield _with_pin(Dependency(name, "npm", spec, manifest=rel, group=group))


def parse_cargo(path: Path, rel: str) -> Iterator[Dependency]:
    data: Any = _toml(path)
    tables = [
        ("runtime", data.get("dependencies", {})),
        ("dev", data.get("dev-dependencies", {})),
        ("dev", data.get("build-dependencies", {})),
        ("runtime", data.get("workspace", {}).get("dependencies", {})),
    ]
    for group, table in tables:
        for name, value in table.items():
            if isinstance(value, dict):
                value = cast("dict[str, Any]", value)
                if "path" in value or "git" in value:
                    continue
                name = str(value.get("package", name))
                value = value.get("version", "")
            yield Dependency(name, "cargo", str(value), manifest=rel, group=group)


def parse_go_mod(path: Path, rel: str) -> Iterator[Dependency]:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = re.findall(r"^\s*require\s+(\S+)\s+(\S+)(.*)$", text, re.MULTILINE)
    for block in re.findall(r"require\s*\((.*?)\)", text, re.DOTALL):
        lines += re.findall(r"^\s*(\S+)\s+(v\S+)(.*)$", block, re.MULTILINE)
    for module, version, rest in lines:
        group = "indirect" if "indirect" in rest else "runtime"
        yield Dependency(module, "golang", version, version, rel, group, "pinned")


def parse_gemfile(path: Path, rel: str) -> Iterator[Dependency]:
    pattern = r"""^\s*gem\s+['"]([^'"]+)['"](?:\s*,\s*['"]([^'"]+)['"])?"""
    for name, spec in re.findall(pattern, path.read_text(encoding="utf-8"), re.MULTILINE):
        yield Dependency(name, "gem", spec, manifest=rel)


def parse_composer(path: Path, rel: str) -> Iterator[Dependency]:
    data: Any = _json(path)
    for key, group in (("require", "runtime"), ("require-dev", "dev")):
        for name, spec in (data.get(key) or {}).items():
            if "/" in name:  # php, ext-* platform gereksinimidir
                yield _with_pin(Dependency(name, "composer", str(spec), manifest=rel, group=group))


def parse_pom(path: Path, rel: str) -> Iterator[Dependency]:
    root = ET.parse(path).getroot()
    ns = {"m": root.tag[1:].split("}")[0]} if root.tag.startswith("{") else {}
    p = "m:" if ns else ""
    props = {}
    for prop in root.findall(f"{p}properties/*", ns):
        props[prop.tag.split("}")[-1]] = (prop.text or "").strip()
    for dep in root.iter(f"{{{ns['m']}}}dependency" if ns else "dependency"):
        group = dep.findtext(f"{p}groupId", "", ns).strip()
        artifact = dep.findtext(f"{p}artifactId", "", ns).strip()
        version = dep.findtext(f"{p}version", "", ns).strip()
        version = re.sub(r"\$\{([^}]+)\}", lambda m: props.get(m.group(1), m.group(0)), version)
        scope = dep.findtext(f"{p}scope", "", ns).strip()
        if group and artifact and "${" not in group:
            kind = "dev" if scope == "test" else "runtime"
            yield _with_pin(
                Dependency(f"{group}:{artifact}", "maven", version, manifest=rel, group=kind)
            )


def parse_gradle(path: Path, rel: str) -> Iterator[Dependency]:
    """Gradle betiğindeki `"grup:ad:sürüm"` dizgileri (Kotlin ya da Groovy DSL)."""
    text = path.read_text(encoding="utf-8", errors="replace")
    pattern = r"""(\w+)\s*\(?\s*['"]([\w.\-]+):([\w.\-]+):([\w.\-+]+)['"]"""
    for config, group, artifact, version in re.findall(pattern, text):
        kind = "dev" if "test" in config.lower() else "runtime"
        yield _with_pin(
            Dependency(f"{group}:{artifact}", "maven", version, manifest=rel, group=kind)
        )


def parse_version_catalog(path: Path, rel: str) -> Iterator[Dependency]:
    data: Any = _toml(path)
    versions = {k: v for k, v in data.get("versions", {}).items() if isinstance(v, str)}
    for spec in data.get("libraries", {}).values():
        if isinstance(spec, str):
            coords = spec.split(":")
            module, version = ":".join(coords[:2]), coords[2] if len(coords) > 2 else ""
        else:
            module = spec.get("module") or f"{spec.get('group')}:{spec.get('name')}"
            ref = spec.get("version", "")
            version = versions.get(ref.get("ref", ""), "") if isinstance(ref, dict) else ref
        yield _with_pin(Dependency(module, "maven", str(version), manifest=rel))


def parse_csproj(path: Path, rel: str) -> Iterator[Dependency]:
    root = ET.parse(path).getroot()
    for ref in root.iter():
        if ref.tag.split("}")[-1] in {"PackageReference", "package"}:
            name = ref.get("Include") or ref.get("id")
            version = ref.get("Version") or ref.get("version") or ref.findtext("Version") or ""
            if name:
                yield _with_pin(Dependency(name, "nuget", version, manifest=rel))


def parse_pubspec(path: Path, rel: str) -> Iterator[Dependency]:
    data: Any = _yaml(path)
    for key, group in (("dependencies", "runtime"), ("dev_dependencies", "dev")):
        for name, spec in (data.get(key) or {}).items():
            if isinstance(spec, dict):
                continue  # sdk: flutter, path:, git:
            yield _with_pin(Dependency(name, "pub", str(spec or ""), manifest=rel, group=group))


def parse_conda(path: Path, rel: str) -> Iterator[Dependency]:
    data: Any = _yaml(path)
    for item in data.get("dependencies") or []:
        if isinstance(item, dict):
            for pip_item in cast("dict[str, list[str]]", item).get("pip", []):
                if parsed := _pep508(pip_item):
                    yield _with_pin(Dependency(parsed[0], "pypi", parsed[1], manifest=rel))
        elif isinstance(item, str) and not item.startswith("python"):
            name = re.split(r"(?=[=<>!])", item, maxsplit=1)[0]
            spec = item[len(name) :].lstrip("=")
            yield _with_pin(Dependency(name.split("::")[-1], "conda", spec, manifest=rel))


def parse_dockerfile(path: Path, rel: str) -> Iterator[Dependency]:
    stages: set[str] = set()  # `FROM x AS derleme` sonrası `FROM derleme` imaj değil
    pattern = r"^\s*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?"
    text = path.read_text(encoding="utf-8")
    for match in re.finditer(pattern, text, re.MULTILINE | re.IGNORECASE):
        image, alias = match.group(1), match.group(2)
        if alias:
            stages.add(alias.lower())
        if "$" in image or image == "scratch" or image.lower() in stages:
            continue
        name, _, tag = image.split("@")[0].partition(":")
        if "." in name.split("/")[0]:  # ghcr.io/..., kayıt adresi: Docker Hub dışı
            continue
        yield _with_pin(Dependency(name, "docker", tag, manifest=rel, group="tooling"))


def parse_workflow(path: Path, rel: str) -> Iterator[Dependency]:
    text = path.read_text(encoding="utf-8", errors="replace")
    for action, ref in re.findall(
        r"uses:\s*['\"]?([\w.\-]+/[\w.\-]+)(?:/[^@\s]*)?@([\w.\-]+)", text
    ):
        yield Dependency(action, "githubactions", ref, ref, rel, "tooling", "pinned")


# Kilit dosyaları: ad → (ekosistem, {paket adı: kurulu sürüm})
def lock_uv_poetry(path: Path) -> dict[str, str]:
    data: Any = _toml(path)
    return {
        re.sub(r"[-_.]+", "-", p["name"]).lower(): p["version"]
        for p in data.get("package", [])
        if "version" in p
    }


def lock_pipfile(path: Path) -> dict[str, str]:
    data: Any = _json(path)
    found: dict[str, str] = {}
    for section in ("default", "develop"):
        for name, info in (data.get(section) or {}).items():
            if isinstance(info, dict) and str(info.get("version", "")).startswith("=="):
                found[re.sub(r"[-_.]+", "-", name).lower()] = info["version"][2:]
    return found


def lock_npm(path: Path) -> dict[str, str]:
    data: Any = _json(path)
    found: dict[str, str] = {}
    for key, info in (data.get("packages") or {}).items():
        if key.startswith("node_modules/") and "/node_modules/" not in key[13:]:
            found[key[13:]] = info.get("version", "")
    for name, info in (data.get("dependencies") or {}).items():  # lockfileVersion 1
        found.setdefault(name, info.get("version", ""))
    return found


def lock_pnpm(path: Path) -> dict[str, str]:
    data: Any = _yaml(path)
    found: dict[str, str] = {}
    importer = (data.get("importers") or {}).get(".", data)
    for key in ("dependencies", "devDependencies", "optionalDependencies"):
        for name, info in (importer.get(key) or {}).items():
            version = info.get("version", "") if isinstance(info, dict) else str(info)
            found[name] = re.split(r"[(_]", version)[0]
    return found


def lock_yarn(path: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    name = ""
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line and not line.startswith((" ", "#")):
            first = line.split(",")[0].strip().strip('"').rstrip(":")
            name = first.rsplit("@", 1)[0] if first.count("@") > (first[0] == "@") else first
        elif match := re.match(r'^\s+version:?\s+"?([^"\s]+)"?', line):
            found.setdefault(name, match.group(1))
    return found


def lock_cargo(path: Path) -> dict[str, str]:
    data: Any = _toml(path)
    return {p["name"]: p["version"] for p in data.get("package", [])}


def lock_gemfile(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    return dict(re.findall(r"^    ([\w.\-]+) \(([^)]+)\)$", text, re.MULTILINE))


def lock_composer(path: Path) -> dict[str, str]:
    data: Any = _json(path)
    packages = (data.get("packages") or []) + (data.get("packages-dev") or [])
    return {p["name"]: str(p["version"]).lstrip("v") for p in packages}


def lock_pubspec(path: Path) -> dict[str, str]:
    data: Any = _yaml(path)
    return {n: str(i.get("version", "")) for n, i in (data.get("packages") or {}).items()}


# Dosya adı (ya da glob) → ayrıştırıcı. Sıra önemsiz; yol eşleşmesi `_parser_for`'da.
MANIFESTS: dict[str, Parser] = {
    "pyproject.toml": parse_pyproject,
    "requirements*.txt": parse_requirements,
    "requirements/*.txt": parse_requirements,
    "Pipfile": parse_pipfile,
    "package.json": parse_package_json,
    "Cargo.toml": parse_cargo,
    "go.mod": parse_go_mod,
    "Gemfile": parse_gemfile,
    "composer.json": parse_composer,
    "pom.xml": parse_pom,
    "build.gradle": parse_gradle,
    "build.gradle.kts": parse_gradle,
    "libs.versions.toml": parse_version_catalog,
    "*.csproj": parse_csproj,
    "*.fsproj": parse_csproj,
    "packages.config": parse_csproj,
    "pubspec.yaml": parse_pubspec,
    "environment.yml": parse_conda,
    "environment.yaml": parse_conda,
    "Dockerfile": parse_dockerfile,
    "*.Dockerfile": parse_dockerfile,
    ".github/workflows/*.yml": parse_workflow,
    ".github/workflows/*.yaml": parse_workflow,
}
LOCKS: dict[str, tuple[str, Callable[[Path], dict[str, str]]]] = {
    "uv.lock": ("pypi", lock_uv_poetry),
    "poetry.lock": ("pypi", lock_uv_poetry),
    "Pipfile.lock": ("pypi", lock_pipfile),
    "package-lock.json": ("npm", lock_npm),
    "pnpm-lock.yaml": ("npm", lock_pnpm),
    "yarn.lock": ("npm", lock_yarn),
    "Cargo.lock": ("cargo", lock_cargo),
    "Gemfile.lock": ("gem", lock_gemfile),
    "composer.lock": ("composer", lock_composer),
    "pubspec.lock": ("pub", lock_pubspec),
}


def _parser_for(rel: Path) -> Parser | None:
    for pattern, parser in MANIFESTS.items():
        if "/" in pattern:
            if rel.match(pattern):
                return parser
        elif Path(rel.name).match(pattern):
            return parser
    return None


def _walk(root: Path, linked: list[str]) -> Iterator[Path]:
    """Files to look at; folder links are not entered, their paths go to `linked`."""
    stack = [(root, 0)]
    while stack:
        folder, depth = stack.pop()
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir():
                hidden_ok = entry.name in {".github", "workflows"}
                if entry.name in SKIP_DIRS or (entry.name.startswith(".") and not hidden_ok):
                    continue
                if links.is_link(entry):
                    linked.append(entry.relative_to(root).as_posix())
                elif depth < MAX_DEPTH:
                    stack.append((entry, depth + 1))
            elif entry.is_file():
                yield entry


def scan(root: Path) -> Scan:
    """Projedeki bütün bağımlılık dosyalarını okur; kilit dosyalarından kurulu sürümü ekler."""
    root = root.resolve()
    result = Scan(root)
    locks: dict[Path, list[tuple[str, dict[str, str], str]]] = {}
    files = sorted(_walk(root, result.linked))
    for path in files:
        rel = path.relative_to(root)
        if path.name in LOCKS:
            ecosystem, reader = LOCKS[path.name]
            try:
                locks.setdefault(path.parent, []).append((ecosystem, reader(path), path.name))
            except (
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                OSError,
                yaml.YAMLError,
            ) as exc:
                result.errors.append(f"{rel.as_posix()}: {type(exc).__name__}")
    for path in files:
        rel = path.relative_to(root)
        parser = _parser_for(rel)
        if parser is None:
            if path.name in UNPARSED or path.name.endswith(UNPARSED_SUFFIXES):
                result.unparsed.append(rel.as_posix())
            continue
        try:
            found = list(parser(path, rel.as_posix()))
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            ET.ParseError,
            yaml.YAMLError,
        ) as exc:
            result.errors.append(f"{rel.as_posix()}: {type(exc).__name__}: {exc}"[:200])
            continue
        if not found:
            continue
        result.manifests.append(rel.as_posix())
        for dep in found:
            if dep.installed is None:
                dep = _from_lock(dep, path.parent, root, locks)
            result.dependencies.append(dep)
    return result


def _from_lock(
    dep: Dependency,
    folder: Path,
    root: Path,
    locks: dict[Path, list[tuple[str, dict[str, str], str]]],
) -> Dependency:
    """En yakın üst klasördeki kilit dosyası (monorepo'da kök kilidi alt paketleri kapsar)."""
    key = re.sub(r"[-_.]+", "-", dep.name).lower() if dep.ecosystem == "pypi" else dep.name
    current = folder
    while True:
        for ecosystem, versions, lock_name in locks.get(current, []):
            if ecosystem == dep.ecosystem and versions.get(key):
                return replace(dep, installed=versions[key], installed_from=lock_name)
        if current == root or root not in current.parents:
            return dep
        current = current.parent
