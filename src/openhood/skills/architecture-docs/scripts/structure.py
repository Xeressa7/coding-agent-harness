"""Modelless structure analysis of a project: packages, import graph, entry points, API endpoints,
data models, background jobs, external dependencies. Python, JS/TS and Java sources.

    python3 archdoc.py structure [project]     JSON on stdout

Standard library only. The harness (design_guide) splits the project into packages from this
output and has the model read them one by one; nothing here asks a model anything.
"""

from __future__ import annotations

import ast
import json
import math
import os
import re
import stat
import tomllib
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

LANG = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".java": "java",
}
JS_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
SCREEN_DIRS = {"pages", "screens", "views", "routes", "ekran", "ekranlar", "sayfalar"}
HELPER_NAMES = (
    "common", "util", "helper", "lock", "error", "hata", "icons", "format", "toast", "skeleton",
    "modal", "panel", "types", "constants", "config", "const", "exceptions", "logger",
)  # fmt: skip
SKIP_DIRS = {
    "node_modules", "venv", "env", "dist", "build", "target", "site-packages", "wt", "worktrees",
    "vendor", "third_party", "public", "static", "release", "coverage", "out", "logs", "cache",
    "__pycache__", "bower_components", "dist-electron", "dist-paket", "release-maps",
}  # fmt: skip
TEST_DIRS = {
    "tests",
    "test",
    "__tests__",
    "spec",
    "specs",
    "e2e",
    "cypress",
    "fixtures",
    "__mocks__",
}
# Folders of a sub-project root that are tools around the code, not the product.
HELPER_AT_ROOT = {
    "scripts", "tools", "tests", "test", "examples", "example", "demo", "demos", "bench",
    "benchmarks", "docs", "kurulum", "deploy", "ci", "research", "research_notes", "arastirma",
    "playground", "sandbox", "experiments", "prototypes", "legacy", "samples", "tasks",
    "tasks-intent", "fixtures", "testdata", "test-data", "benchmark", "smoke",
}  # fmt: skip
HELPER_ANYWHERE = {"migrations", "alembic", "versions"}
MANIFESTS = (
    "pyproject.toml", "setup.py", "package.json", "pom.xml", "build.gradle", "Cargo.toml", "go.mod",
    "requirements.txt",
)  # fmt: skip
MAX_FILES = 25_000
MAX_READ = 400_000
MAX_LIST = 200
MAX_GROUPS = 80
TARGET_GROUPS = 14
SPLIT_SHARE = 0.4
CENTRAL_NAMES = {
    "main", "app", "index", "server", "router", "routes", "service", "services", "models",
    "model", "schema", "schemas", "store", "api", "manager", "core",
}  # fmt: skip

HTTP = "get|post|put|delete|patch|head|options"
PY_ROUTE = re.compile(
    rf"^\s*@(\w+)\.(?P<verb>{HTTP}|route|websocket)\(\s*(?:path\s*=\s*)?[rf]?[\"'](?P<path>[^\"']*)[\"']",
    re.M,
)
JS_ROUTE = re.compile(
    rf"\b(?:app|router|server|fastify|route|routes)\.(?P<verb>{HTTP}|all|use)\(\s*[\"'`](?P<path>/[^\"'`]*)[\"'`]"
    r"\s*,\s*(?:async\b|\(|function\b|[A-Za-z_][\w.]*\s*[,)])"  # a handler, not a client call
)
NEST_ROUTE = re.compile(
    r"^\s*@(?P<verb>Get|Post|Put|Delete|Patch)\(\s*[\"'`]?(?P<path>[^\"'`)]*)", re.M
)
DJANGO_URL = re.compile(r"\b(?:re_)?path\(\s*r?[\"'](?P<path>[^\"']*)[\"']\s*,")
SPRING_ROUTE = re.compile(
    r"@(?P<verb>Get|Post|Put|Delete|Patch|Request)Mapping\(\s*(?:value\s*=\s*)?\"(?P<path>[^\"]*)\""
)
JOB_PATTERNS = (
    (re.compile(r"@\w*\.?(?:shared_task|task)\b|@celery\.task|@app\.task"), "celery"),
    (
        re.compile(r"\.add_job\(|@\w+\.scheduled_job\(|BackgroundScheduler\(|AsyncIOScheduler\("),
        "apscheduler",
    ),
    (re.compile(r"asyncio\.create_task\([^\n]*\bname\s*="), "asyncio-task"),
    (
        re.compile(r"@repeat_every\(|@\w+\.on_event\(\s*[\"']startup|BackgroundTasks"),
        "fastapi-background",
    ),
    (re.compile(r"@dramatiq\.actor|@\w+\.job\b|rq\.Queue\("), "queue-worker"),
    (re.compile(r"cron\.schedule\(|new\s+CronJob\(|node-cron"), "cron"),
    (re.compile(r"new\s+(?:Queue|Worker)\(\s*[\"'`]|agenda\.define\("), "queue-worker"),
    (re.compile(r"@Scheduled\(|@Async\b"), "spring-scheduled"),
)
JS_IMPORT = re.compile(
    r"""(?:import|export)\s[^'"`;]*?from\s*['"]([^'"]+)['"]|import\s*['"]([^'"]+)['"]"""
    r"""|require\(\s*['"]([^'"]+)['"]\s*\)|import\(\s*['"]([^'"]+)['"]\s*\)"""
)
JAVA_IMPORT = re.compile(r"^import\s+(?:static\s+)?([\w.]+?)(?:\.\*)?;", re.M)
JAVA_PACKAGE = re.compile(r"^package\s+([\w.]+);", re.M)
PY_MODEL_BASES = {
    "Base": "sqlalchemy", "DeclarativeBase": "sqlalchemy", "SQLModel": "sqlmodel",
    "Model": "orm", "BaseModel": "pydantic", "BaseSettings": "pydantic",
}  # fmt: skip
JS_MODELS = (
    (re.compile(r"@Entity\(\s*(?:[\"']([\w-]+)[\"'])?"), "typeorm"),
    (re.compile(r"mongoose\.model\(\s*[\"'](\w+)[\"']"), "mongoose"),
    (re.compile(r"sequelize\.define\(\s*[\"'](\w+)[\"']"), "sequelize"),
)
PRISMA_MODEL = re.compile(r"^model\s+(\w+)\s*\{", re.M)
JAVA_ENTITY = re.compile(r"@(?:Entity|Document)\b[\s\S]{0,200}?class\s+(\w+)")


@dataclass
class Source:
    path: str
    lang: str
    lines: int
    project: str
    text: str = field(repr=False, default="")
    imports: set[str] = field(default_factory=set)  # resolved: paths of other sources
    external: set[str] = field(default_factory=set)
    endpoints: list[dict[str, object]] = field(default_factory=list)
    models: list[dict[str, str]] = field(default_factory=list)
    jobs: list[dict[str, str]] = field(default_factory=list)
    entry: str = ""


def _is_link(path: str | Path) -> bool:
    """A symlink or a Windows junction; an entry that cannot be read counts as one."""
    try:
        info = os.lstat(path)
    except OSError:
        return True
    reparse = getattr(info, "st_file_attributes", 0) & 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
    # tag bit 0x20000000: the entry stands for another path
    return stat.S_ISLNK(info.st_mode) or bool(reparse and info.st_reparse_tag & 0x20000000)


def _walk(root: Path) -> Iterator[tuple[Path, list[str], list[str]]]:
    """`os.walk` that leaves folder links out (on Python 3.12 it enters junctions)."""
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not _is_link(os.path.join(folder, d))]
        yield Path(folder), dirs, files


def _safe_path(root: Path, path: Path) -> Path | None:
    """The resolved path when it is a regular file inside `root` (no FIFO, no link out)."""
    try:
        base = root.resolve()
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_relative_to(base):
        return None
    try:
        if not resolved.is_file():
            return None
    except OSError:
        return None
    return resolved


def _safe_read_text(root: Path, path: Path, limit: int | None = None) -> str:
    """Read a project file only when it is a plain file inside the project; never opens a FIFO
    or a symlink that leads elsewhere."""
    resolved = _safe_path(root, path)
    if resolved is None:
        return ""
    try:
        with resolved.open(encoding="utf-8", errors="replace") as handle:
            return handle.read(limit) if limit is not None else handle.read()
    except OSError:
        return ""


def _read(root: Path, path: Path) -> str:
    return _safe_read_text(root, path, MAX_READ)


def _is_test(rel: str) -> bool:
    parts = rel.split("/")
    name = parts[-1]
    return (
        any(p in TEST_DIRS for p in parts[:-1])
        or name.startswith("test_")
        or name in {"conftest.py", "setupTests.ts", "setupTests.js"}
        or bool(
            re.search(
                r"(?:_test\.py|\.test\.[jt]sx?|\.spec\.[jt]sx?|\.d\.ts|Test\.java|Tests\.java)$",
                name,
            )
        )
    )


def _regular(path: Path, root: Path) -> bool:
    """A plain file inside the project (no FIFO, no link that leads out of the root)."""
    return _safe_path(root, path) is not None


def walk(root: Path) -> tuple[list[str], dict[str, str], Counter[str]]:
    """(source files, manifest dir -> manifest, language counts of everything skipped as tests)."""
    files: list[str] = []
    manifests: dict[str, str] = {}
    tests: Counter[str] = Counter()
    for folder, dirs, names in _walk(root):
        rel_dir = folder.relative_to(root).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        dirs[:] = sorted(
            d for d in dirs
            if d not in SKIP_DIRS and not d.startswith(".") and not d.endswith(".egg-info")
        )  # fmt: skip
        for name in sorted(names):
            if name.startswith(".") or not _regular(folder / name, root):
                continue
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if name in MANIFESTS:
                manifests.setdefault(rel_dir, name)
            lang = LANG.get(Path(name).suffix)
            if lang is None:
                continue
            if _is_test(rel):
                tests[lang] += 1
            elif len(files) < MAX_FILES:
                files.append(rel)
    return files, manifests, tests


def _minified(root: Path, path: Path) -> bool:
    """Bundled or minified output: very long lines, or a content-hash in the file name."""
    if path.suffix not in {".js", ".mjs", ".cjs"}:
        return False
    if re.search(r"\.min\.|[-.][0-9a-f]{12,}\.", path.name):
        return True
    try:
        size = path.stat().st_size
        head = _read(root, path)[:20000]
    except OSError:
        return False
    return size > 3000 and head.count("\n") * 300 < len(head)


def project_of(rel: str, manifests: dict[str, str]) -> str:
    """Nearest ancestor folder holding a manifest ("" = the root)."""
    parts = rel.split("/")[:-1]
    for end in range(len(parts), 0, -1):
        folder = "/".join(parts[:end])
        if folder in manifests:
            return folder
    return ""


def helper_file(rel: str, project: str, package_dirs: set[str]) -> bool:
    """A file in a tools folder (scripts, examples, ...) next to its project root or one level
    below a top folder, or in a migrations folder. A Python package of that name is product code."""
    inside = rel[len(project) + 1 :] if project else rel
    parts = rel.split("/")
    base = len(project.split("/")) if project else 0
    for index, part in enumerate(inside.split("/")[:-1]):
        folder = "/".join(parts[: base + index + 1])
        if part in HELPER_AT_ROOT and folder not in package_dirs:
            under_source = index > 0 and parts[base + index - 1] in {"src", "lib", "app"}
            if index == 0 or (base + index <= 1 and not under_source):
                return True
        if part in HELPER_ANYWHERE:
            return True
    return False


# --- Python ------------------------------------------------------------------------------------


def python_modules(paths: list[str], root: Path) -> dict[str, str]:
    """Dotted module name -> file, with names counted from the first folder without `__init__`."""
    modules: dict[str, str] = {}
    for rel in paths:
        path = root / rel
        parts = [] if path.name == "__init__.py" else [path.stem]
        folder = path.parent
        while (folder / "__init__.py").is_file() and folder != root:
            parts.insert(0, folder.name)
            folder = folder.parent
        if parts:
            modules.setdefault(".".join(parts), rel)
    return modules


def _py_resolve(name: str, modules: dict[str, str]) -> str | None:
    while name:
        if name in modules:
            return modules[name]
        name = name.rpartition(".")[0]
    return None


def analyze_python(src: Source, text: str, module: str, modules: dict[str, str]) -> None:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return
    package = module if src.path.endswith("__init__.py") else module.rpartition(".")[0]
    tops = {m.split(".")[0] for m in modules}
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                up = package.split(".")
                up = up[: len(up) - (node.level - 1)] if node.level > 1 else up
                base = ".".join([*up, *([base] if base else [])])
            members = [f"{base}.{a.name}" for a in node.names]
            deeper = any(
                (r := _py_resolve(m, modules)) and r != _py_resolve(base, modules) for m in members
            )
            names = members if deeper else [base, *members]  # `from pkg import mod` is not pkg
        for name in names:
            target = _py_resolve(name, modules)
            if target and target != src.path:
                src.imports.add(target)
            elif (
                name
                and name.split(".")[0] not in tops
                and not (isinstance(node, ast.ImportFrom) and node.level)
            ):
                src.external.add(name.split(".")[0])
        if isinstance(node, ast.ClassDef):
            kind = _py_model_kind(node)
            if kind:
                src.models.append({"name": node.name, "kind": kind})
    for match in PY_ROUTE.finditer(text):
        src.endpoints.append(_endpoint(text, match, "route"))
    if re.search(r"\burlpatterns\b", text):
        src.endpoints += [_endpoint(text, m, "django") for m in DJANGO_URL.finditer(text)]
    _scan_jobs(src, text)
    if re.search(r"\b(?:FastAPI|Flask|Quart|Starlette|Sanic)\(|\bcreate_app\b", text):
        src.entry = src.entry or "web-app"
    if re.search(r"^if\s+__name__\s*==", text, re.M):
        src.entry = src.entry or "main-guard"
    if Path(src.path).name in {"__main__.py", "manage.py", "wsgi.py", "asgi.py"}:
        src.entry = src.entry or "main"


def _py_model_kind(node: ast.ClassDef) -> str:
    for base in node.bases:
        name = ast.unparse(base)
        tail = name.rpartition(".")[2]
        if tail in {"Model", "Base", "SQLModel", "BaseModel", "BaseSettings"}:
            if tail == "Model" and not name.startswith(("db.", "models.")):
                continue
            return PY_MODEL_BASES[tail]
    return ""


# --- JS / TS -----------------------------------------------------------------------------------


def _alias_roots(root: Path, project: str) -> dict[str, str]:
    """`@/x` style aliases of a project's tsconfig (`paths`), first target folder only."""
    found: dict[str, str] = {}
    config = root / project / "tsconfig.json"
    text = _read(root, config)
    text = re.sub(r"/\*.*?\*/|^\s*//.*$", "", text, flags=re.S | re.M)
    try:
        data = json.loads(text)
    except ValueError:
        return {"@/": f"{project}/src/".lstrip("/")}
    opts = data.get("compilerOptions", {}) if isinstance(data, dict) else {}
    base = str(opts.get("baseUrl", "."))
    for key, targets in (opts.get("paths") or {}).items():
        if isinstance(targets, list) and targets:
            prefix = key.rstrip("*")
            target = str(targets[0]).rstrip("*")
            folder = os.path.normpath(os.path.join(project, base, target)).replace("\\", "/")
            found[prefix] = folder.strip("/") + "/"
    if not found:
        found["@/"] = f"{project}/src/".lstrip("/")
    return found


def _js_resolve(spec: str, src: Source, known: set[str], aliases: dict[str, str]) -> str | None:
    base: str | None = None
    if spec.startswith("."):
        base = os.path.normpath(os.path.join(os.path.dirname(src.path), spec)).replace("\\", "/")
    else:
        for prefix, folder in aliases.items():
            if prefix and spec.startswith(prefix):
                base = folder + spec[len(prefix) :]
                break
    if base is None:
        return None
    for tail in ("", *JS_EXT, *(f"/index{e}" for e in JS_EXT)):
        if f"{base}{tail}" in known:
            return f"{base}{tail}"
    stem = re.sub(r"\.(?:js|jsx|mjs|cjs)$", "", base)  # `./x.js` in TypeScript means x.ts
    for tail in JS_EXT:
        if f"{stem}{tail}" in known:
            return f"{stem}{tail}"
    return None


def analyze_js(src: Source, text: str, known: set[str], aliases: dict[str, str]) -> None:
    for match in JS_IMPORT.finditer(text):
        spec = next(g for g in match.groups() if g)
        target = _js_resolve(spec, src, known, aliases)
        if target and target != src.path:
            src.imports.add(target)
        elif not spec.startswith((".", "@/", "~/", "/")):
            parts = spec.split("/")
            src.external.add("/".join(parts[:2]) if spec.startswith("@") else parts[0])
    for match in JS_ROUTE.finditer(text):
        if match.group("verb") != "use":
            src.endpoints.append(_endpoint(text, match, "express"))
    for match in NEST_ROUTE.finditer(text):
        src.endpoints.append(_endpoint(text, match, "nest"))
    name = Path(src.path).name
    parts = src.path.split("/")
    if re.fullmatch(r"route\.[jt]s", name) and "app" in parts:
        verbs = re.findall(rf"export\s+(?:async\s+)?(?:function|const)\s+({HTTP.upper()})\b", text)
        folder = "/".join(parts[parts.index("app") + 1 : -1])
        src.endpoints += [
            {"method": v, "path": "/" + folder, "line": 1, "kind": "next"} for v in verbs
        ]
    if "pages" in parts and "api" in parts[parts.index("pages") :]:
        tail = "/".join(parts[parts.index("pages") + 1 :])
        src.endpoints.append(
            {
                "method": "ANY",
                "path": "/" + re.sub(r"\.[jt]sx?$", "", tail),
                "line": 1,
                "kind": "next",
            }
        )
    for pattern, kind in JS_MODELS:
        for match in pattern.finditer(text):
            src.models.append({"name": match.group(1) or name, "kind": kind})
    _scan_jobs(src, text)
    if re.search(r"\b(?:express|fastify|Koa|createServer)\(|NestFactory\.create", text):
        src.entry = src.entry or "web-app"
    if re.fullmatch(r"(?:main|index|server|app)\.[jt]sx?", name) and len(parts) <= 4:
        src.entry = src.entry or "main"


# --- Java --------------------------------------------------------------------------------------


def analyze_java(src: Source, text: str, classes: dict[str, str]) -> None:
    for name in JAVA_IMPORT.findall(text):
        target = classes.get(name)
        if target and target != src.path:
            src.imports.add(target)
        elif target is None and not name.startswith(("java.", "javax.")):
            src.external.add(".".join(name.split(".")[:2]))
    for match in SPRING_ROUTE.finditer(text):
        src.endpoints.append(_endpoint(text, match, "spring"))
    src.models += [{"name": n, "kind": "jpa"} for n in JAVA_ENTITY.findall(text)]
    _scan_jobs(src, text)
    if "@SpringBootApplication" in text:
        src.entry = "spring-boot"
    elif re.search(r"public\s+static\s+void\s+main\s*\(", text):
        src.entry = src.entry or "main"


# --- shared ------------------------------------------------------------------------------------


def _endpoint(text: str, match: re.Match[str], kind: str) -> dict[str, object]:
    verb = (match.groupdict().get("verb") or "ANY").upper()
    return {
        "method": verb,
        "path": match.group("path"),
        "line": text.count("\n", 0, match.start()) + 1,
        "kind": kind,
    }


def _scan_jobs(src: Source, text: str) -> None:
    if "re.compile(" in text:  # a tool that matches these patterns is not a job itself
        return
    seen: set[str] = set()
    for pattern, kind in JOB_PATTERNS:
        if kind not in seen and pattern.search(text):
            seen.add(kind)
            src.jobs.append({"name": Path(src.path).stem, "kind": kind})


# --- grouping ----------------------------------------------------------------------------------


def _children(files: list[str], base: str) -> dict[str, list[str]]:
    """Files under `base` grouped by the next path part ("" key: files directly in `base`)."""
    cut = len(base) + 1 if base else 0
    groups: dict[str, list[str]] = defaultdict(list)
    for rel in files:
        rest = rel[cut:]
        head = rest.split("/", 1)[0] if "/" in rest else ""
        groups[head].append(rel)
    return groups


def group_project(files: list[str], project: str) -> dict[str, list[str]]:
    """Split one project's files into package groups: start from its top folders, then split the
    biggest group while it holds too much; a wrapper folder (`src` -> `src/pkg`) is stepped into."""
    groups: dict[str, list[str]] = {}
    for head, members in _children(files, project).items():
        key = f"{project}/{head}" if head and project else head or project
        groups[key or "."] = members
    splits = 0
    for _ in range(12):
        biggest = max(groups, key=lambda g: len(groups[g]))
        members = groups[biggest]
        if len(members) < SPLIT_SHARE * len(files) or len(members) < 12 or biggest == ".":
            break
        sub = _children(members, biggest)
        folders = [k for k in sub if k]
        if len(folders) == 1 and len(sub.get("", [])) <= 1:
            del groups[biggest]
            groups[f"{biggest}/{folders[0]}"] = sub[folders[0]] + sub.get("", [])
            continue
        if len(folders) < 2 or splits >= 4 or len(groups) >= TARGET_GROUPS:
            break
        splits += 1
        del groups[biggest]
        for head, part in sub.items():
            groups[f"{biggest}/{head}" if head else biggest] = part
    return groups


def build(root: Path) -> dict[str, object]:
    root = root.resolve()
    all_files, manifests, test_counts = walk(root)
    py_dirs = {Path(f).parent.as_posix() for f in all_files if f.endswith("__init__.py")}
    all_files = [f for f in all_files if not _minified(root, root / f)]
    sources: dict[str, Source] = {}
    for rel in all_files:
        project = project_of(rel, manifests)
        if helper_file(rel, project, py_dirs):
            continue
        sources[rel] = Source(rel, LANG[Path(rel).suffix], 0, project)
    for rel, src in sources.items():
        src.text = _read(root, root / rel)
        src.lines = src.text.count("\n") + 1
    py_paths = [p for p, s in sources.items() if s.lang == "python"]
    modules = python_modules(py_paths, root)
    names = {v: k for k, v in modules.items()}
    known = set(sources)
    classes = {}
    for rel, src in sources.items():
        if src.lang == "java":
            pkg = JAVA_PACKAGE.search(src.text)
            if pkg:
                classes[f"{pkg.group(1)}.{Path(rel).stem}"] = rel
    aliases: dict[str, dict[str, str]] = {}
    for src in sources.values():
        if src.lang == "python":
            analyze_python(src, src.text, names.get(src.path, Path(src.path).stem), modules)
        elif src.lang in {"javascript", "typescript"}:
            if src.project not in aliases:
                aliases[src.project] = _alias_roots(root, src.project)
            analyze_js(src, src.text, known, aliases[src.project])
        else:
            analyze_java(src, src.text, classes)
    prisma = [root / f for f in _prisma_files(root)]  # no source language, but names the data
    extra_models = [
        {"name": m, "kind": "prisma", "file": p.relative_to(root).as_posix()}
        for p in prisma
        for m in PRISMA_MODEL.findall(_read(root, p))
    ]
    return _assemble(root, sources, manifests, test_counts, extra_models, names)


def _prisma_files(root: Path) -> list[str]:
    found: list[str] = []
    for folder, dirs, names in _walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        found += [
            (folder / n).relative_to(root).as_posix()
            for n in names
            if n.endswith(".prisma") and _regular(folder / n, root)
        ]
    return found[:5]


def _assemble(
    root: Path,
    sources: dict[str, Source],
    manifests: dict[str, str],
    test_counts: Counter[str],
    extra_models: list[dict[str, str]],
    module_of: dict[str, str],
) -> dict[str, object]:
    by_project: dict[str, list[str]] = defaultdict(list)
    for rel, src in sources.items():
        by_project[src.project].append(rel)
    groups: dict[str, list[str]] = {}
    group_project_of: dict[str, str] = {}
    for project, files in by_project.items():
        for key, members in group_project(sorted(files), project).items():
            while key in groups:
                key += "+"
            groups[key] = members
            group_project_of[key] = project
    group_of = {rel: key for key, members in groups.items() for rel in members}
    fan_in: Counter[str] = Counter()
    outside: Counter[str] = Counter()  # importers from another package
    group_edges: Counter[tuple[str, str]] = Counter()
    for rel, src in sources.items():
        for target in src.imports:
            fan_in[target] += 1
            a, b = group_of.get(rel), group_of.get(target)
            if a and b and a != b:
                group_edges[(a, b)] += 1
                outside[target] += 1
    packages: list[dict[str, object]] = []
    for key, members in groups.items():
        incoming = sum(n for (a, b), n in group_edges.items() if b == key)
        uses = sorted({b for (a, b) in group_edges if a == key})
        used_by = sorted({a for (a, b) in group_edges if b == key})
        reps = _representatives(members, sources, fan_in, outside)
        outgoing = sum(n for (a, b), n in group_edges.items() if a == key)
        paths = list(dict.fromkeys(str(e["path"]) for m in members for e in sources[m].endpoints))
        names = list(dict.fromkeys(x["name"] for m in members for x in sources[m].models))
        jobs = list(
            dict.fromkeys(f"{j['name']} ({j['kind']})" for m in members for j in sources[m].jobs)
        )
        screen = any(part in SCREEN_DIRS for part in key.split("/"))
        langs = Counter(sources[m].lang for m in members)
        packages.append(
            {
                "id": key,
                "project": group_project_of[key],
                "lang": langs.most_common(1)[0][0],
                "files": len(members),
                "lines": sum(sources[m].lines for m in members),
                "fan_in": incoming,
                "fan_out": outgoing,
                "screen": screen,
                "entries": sum(1 for m in members if sources[m].entry),
                "endpoint_paths": paths[:8],
                "model_names": names[:8],
                "job_names": jobs[:8],
                "uses": uses,
                "used_by": used_by,
                "representatives": reps,
                "endpoints": sum(len(sources[m].endpoints) for m in members),
                "models": sum(len(sources[m].models) for m in members),
                "jobs": sum(len(sources[m].jobs) for m in members),
            }
        )
    packages.sort(key=lambda p: (-int(str(p["lines"])), str(p["id"])))
    endpoint_files = Counter({rel: len(s.endpoints) for rel, s in sources.items() if s.endpoints})
    projects = [
        {
            "path": path or ".",
            "manifest": name,
            "files": len(by_project.get(path, [])),
            "dependencies": _dependencies(root, root / path, name),
        }
        for path, name in sorted(manifests.items())
        if by_project.get(path)
    ]
    entry_list = _entry_points(root, sources, manifests)
    return {
        "root": root.name,
        "languages": dict(Counter(s.lang for s in sources.values())),
        "tests": dict(test_counts),
        "files": len(sources),
        "projects": projects,
        "packages": packages[:MAX_GROUPS],
        "entry_points": entry_list,
        "flows": _flows(sources, fan_in, group_of, module_of, entry_list),
        "counts": {
            "api_endpoints": sum(len(s.endpoints) for s in sources.values()),
            "data_models": sum(len(s.models) for s in sources.values()) + len(extra_models),
            "background_jobs": sum(len(s.jobs) for s in sources.values()),
        },
        "top_endpoint_files": [{"file": f, "count": n} for f, n in endpoint_files.most_common(12)],
        "api_endpoints": _flat(sources, "endpoints"),
        "data_models": sorted(
            [*_flat(sources, "models"), *extra_models], key=lambda m: m["kind"] == "pydantic"
        )[:MAX_LIST],
        "background_jobs": _flat(sources, "jobs"),
    }


def _representatives(
    members: list[str],
    sources: dict[str, Source],
    fan_in: Counter[str],
    outside: Counter[str],
) -> list[dict[str, object]]:
    """Files worth reading first: endpoints, models and entries weigh most, then size (log),
    orchestrators (imports many) and files others depend on; tiny and helper-named files last."""
    ranked: list[tuple[float, str, list[str]]] = []
    for rel in members:
        src = sources[rel]
        stem = Path(rel).stem.lower()
        why: list[str] = []
        score = 1.5 * math.log1p(src.lines) + 1.0 * math.log1p(fan_in[rel])
        score += 0.8 * math.log1p(outside[rel]) + 2.0 * math.log1p(len(src.imports))
        if src.endpoints:
            why.append(f"{len(src.endpoints)} endpoints")
            score += 3.0 * math.log1p(len(src.endpoints))
        if src.models:
            why.append(f"{len(src.models)} data models")
            score += 3.0 * math.log1p(len(src.models))
        if src.entry:
            why.append(f"entry: {src.entry}")
            score += 5.0
        if src.jobs:
            why.append("background jobs")
            score += 2.0
        if len(src.imports) >= 6:
            why.append(f"orchestrates {len(src.imports)} modules")
        if fan_in[rel]:
            why.append(f"imported by {fan_in[rel]} files")
        if src.lines < 80:
            score -= 4.0
        if any(name in stem for name in HELPER_NAMES) or stem == "__init__":
            score -= 4.0
        ranked.append((score, rel, why))
    ranked.sort(key=lambda r: (-r[0], r[1]))
    found: list[dict[str, object]] = []
    for _, rel, why in ranked[:12]:
        item: dict[str, object] = {
            "file": rel,
            "why": ", ".join(why) or "largest",
            "lines": sources[rel].lines,
        }
        if sources[rel].lines >= 150:
            item["outline"] = _outline(sources[rel])
        found.append(item)
    return found


JS_DEF = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\s*\*?\s*(\w+)|class\s+(\w+)"
    r"|const\s+(\w+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>)"
)


def _outline(src: Source, limit: int = 40) -> list[str]:
    """Definitions with their line numbers, so a long file can be read where it matters."""
    found: list[str] = []
    if src.lang == "python":
        try:
            tree = ast.parse(src.text)
        except (SyntaxError, ValueError):
            return found
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                found.append(f"L{node.lineno} class {node.name}")
                found += [
                    f"L{m.lineno}   def {m.name}"
                    for m in node.body
                    if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and not m.name.startswith("_")
                ][:8]
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.append(f"L{node.lineno} def {node.name}")
    else:
        for number, line in enumerate(src.text.split("\n"), 1):
            match = JS_DEF.match(line)
            if match:
                found.append(f"L{number} {next(g for g in match.groups() if g)}")
    return found[:limit]


FLOW_STEPS = 4
FLOW_ENTRIES = 2


def _flows(
    sources: dict[str, Source],
    fan_in: Counter[str],
    group_of: dict[str, str],
    names: dict[str, str],
    entry_list: list[dict[str, str]],
) -> list[dict[str, object]]:
    """The main call chains of Python entry files: from an entry through the import that leads
    to a package not seen yet and that others depend on most (entry, api, service, data). Only
    real imports; the guide draws them as a sequence diagram when a model's own cannot be
    backed."""
    kinds = {"web-app": 0, "script": 1, "main": 2, "spring-boot": 3}
    entries = sorted(
        (e["file"] for e in entry_list if e["kind"] in kinds and e["file"] in names),
        key=lambda r: (
            next(kinds[e["kind"]] for e in entry_list if e["file"] == r),
            -len(sources[r].imports),
            r,
        ),
    )
    found: list[dict[str, object]] = []
    for entry in entries[:FLOW_ENTRIES]:
        chain = [entry]
        seen = {str(Path(entry).parent)}
        current = entry
        for _ in range(FLOW_STEPS):
            options = [
                c
                for c in sources[current].imports
                if c in names
                and (str(Path(c).parent) not in seen or Path(current).stem == "__init__")
                and sources[c].lines >= 40
                and (not Path(c).stem.startswith("_") or Path(c).stem == "__init__")
                and not any(h in Path(c).stem.lower() for h in HELPER_NAMES)
            ]
            if not options:
                break

            first = len(chain) == 1

            def rank(c: str, first: bool = first) -> tuple[bool, int, str]:
                door = bool(re.search(r"api|route|view|controller|handler", str(Path(c).parent)))
                return (door and first, fan_in[c] + len(sources[c].imports), c)

            current = max(options, key=rank)
            chain.append(current)
            seen.add(str(Path(current).parent))
        if len(chain) >= 2:
            found.append({"steps": [{"file": c, "module": names[c]} for c in chain]})
    return found


def _flat(sources: dict[str, Source], attr: str) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    for rel, src in sources.items():
        for item in getattr(src, attr):
            found.append({**item, "file": rel})
    return found[:MAX_LIST]


def _dependencies(root: Path, folder: Path, manifest: str) -> list[str]:
    names: list[str] = []
    text = _read(root, folder / manifest)
    if manifest == "package.json":
        try:
            data = json.loads(text)
        except ValueError:
            return []
        for key in ("dependencies", "devDependencies"):
            section = data.get(key) if isinstance(data, dict) else None
            if isinstance(section, dict):
                names += [str(k) for k in section]
    elif manifest == "pyproject.toml":
        try:
            data = tomllib.loads(text)
        except ValueError:
            return []
        deps = data.get("project", {}).get("dependencies", [])
        names += [re.split(r"[\s<>=!~;\[]", str(d), maxsplit=1)[0] for d in deps]
    for req in sorted(folder.glob("requirements*.txt"), key=lambda r: r.name != "requirements.txt")[
        :2
    ]:
        for line in _read(root, req).splitlines():
            line = line.strip()
            if line and not line.startswith(("#", "-")):
                names.append(re.split(r"[\s<>=!~;\[]", line, maxsplit=1)[0])
    return list(dict.fromkeys(n for n in names if n))[:60]


def _entry_points(
    root: Path, sources: dict[str, Source], manifests: dict[str, str]
) -> list[dict[str, str]]:
    found: dict[str, str] = {}
    for rel, src in sources.items():
        if src.entry and src.entry != "main-guard":
            found[rel] = src.entry
    for folder, name in manifests.items():
        base = root / folder
        if name == "pyproject.toml":
            try:
                data = tomllib.loads(_read(root, base / name))
            except ValueError:
                continue
            scripts = data.get("project", {}).get("scripts", {})
            for target in scripts.values() if isinstance(scripts, dict) else ():
                module = str(target).split(":")[0].strip().replace(".", "/")
                for cand in (
                    f"src/{module}.py",
                    f"{module}.py",
                    f"src/{module}/__init__.py",
                    f"{module}/__init__.py",
                ):
                    rel = f"{folder}/{cand}".lstrip("/")
                    if rel in sources:
                        found[rel] = "script"
        elif name == "package.json":
            try:
                data = json.loads(_read(root, base / name))
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            mains = [data.get("main")]
            bin_field = data.get("bin")
            mains += list(bin_field.values()) if isinstance(bin_field, dict) else [bin_field]
            for cand in mains:
                if isinstance(cand, str):
                    rel = os.path.normpath(f"{folder}/{cand}").replace("\\", "/").lstrip("./")
                    for guess in (rel, re.sub(r"\.js$", ".ts", rel)):
                        if guess in sources:
                            found[guess] = "package-main"
            for rel in (
                f"{folder}/src/{n}".lstrip("/")
                for n in (
                    "index.ts",
                    "main.ts",
                    "main.tsx",
                    "index.tsx",
                    "server.ts",
                    "app.ts",
                    "index.js",
                    "main.js",
                    "server.js",
                )
            ):
                if rel in sources:
                    found.setdefault(rel, "main")
    if not found:  # a main-guard script only counts when nothing better exists
        found = {rel: "main-guard" for rel, s in sources.items() if s.entry == "main-guard"}
    return [{"file": f, "kind": k} for f, k in sorted(found.items())][:30]


def main(argv: list[str]) -> int:
    print(json.dumps(build(Path(argv[0] if argv else ".")), ensure_ascii=False))
    return 0
