#!/usr/bin/env python3
"""Proje dokümanının koddan çıkan kısmı: olgular, üretilen bloklar ve doğrulama.

Yalnız standart kütüphane; hangi harness ya da model çalıştırırsa çalıştırsın aynı sonucu verir.

    python3 archdoc.py facts [proje]             koddan çıkan olgular (model okusun)
    python3 archdoc.py write <doküman> [proje]   yoksa şablondan kurar, üretilen blokları yeniler
    python3 archdoc.py check <doküman> [proje]   bayat blok, boş bölüm, kodda olmayan ok

Üretilen bloklar `<!-- gen:ad -->` … `<!-- /gen:ad -->` arasındadır ve her `write`ta baştan
yazılır; dokümanın geri kalanı (kullanıcının cevapları, modelin yazdıkları) hiç değişmez.
Şimdilik Python projelerini çözümler; başka dilde olgular boş döner ve bu söylenir.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "build",
    "dist",
    "__pycache__",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "site-packages",
    ".eggs",
    ".idea",
    ".vscode",
}
TEST_DIRS = {"tests", "test", "testing"}
DEPLOY_PATTERNS = (
    "Dockerfile",
    "*.Dockerfile",
    "docker-compose*.yml",
    "docker-compose*.yaml",
    "compose*.yml",
    "compose*.yaml",
    ".github/workflows/*.yml",
    ".github/workflows/*.yaml",
    ".gitlab-ci.yml",
    "Procfile",
    "Makefile",
    "justfile",
    "*.service",
    "k8s/*.yaml",
    "helm/**/Chart.yaml",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "requirements*.txt",
)
MAX_COMPONENTS = 15
MAX_CLASSES_PER_DIAGRAM = 12
MAX_CLASS_DIAGRAMS = 8
SECTION = re.compile(r"^## (\d+)\. ", re.MULTILINE)
BLOCK = re.compile(r"<!-- gen:([\w-]+) -->\n(.*?)<!-- /gen:\1 -->", re.DOTALL)
HINT = re.compile(r"<!--(?! /?gen:).*?-->", re.DOTALL)
OPEN_QUESTION = "Açık soru"
TEMPLATE = Path(__file__).resolve().parent.parent / "references" / "arc42-template.md"


# ------------------------------------------------------------------------------ olgular


@dataclass
class ClassInfo:
    name: str
    module: str
    bases: list[str]
    methods: list[str]
    attributes: dict[str, str]  # ad → tip ifadesi (biliniyorsa)
    line: int


@dataclass
class ModuleInfo:
    name: str
    path: str
    lines: int
    imports: set[str] = field(default_factory=lambda: set[str]())  # projedeki modüller
    external: set[str] = field(default_factory=lambda: set[str]())  # üst düzey dış paketler
    classes: list[ClassInfo] = field(default_factory=lambda: list[ClassInfo]())
    main_guard: bool = False


@dataclass
class Facts:
    root: Path
    modules: dict[str, ModuleInfo]
    depth: int  # bileşen = modül adının ilk `depth` parçası

    def component(self, module: str) -> str:
        return ".".join(module.split(".")[: self.depth])

    def _grouped(self, module: ModuleInfo) -> bool:
        """Üst paketin kendi `__init__`'i alt bileşenlerin yanında ayrı kutu olmasın."""
        shallow = module.name.count(".") + 1 < self.depth
        return not (shallow and module.path.endswith("__init__.py"))

    def components(self) -> dict[str, list[ModuleInfo]]:
        groups: dict[str, list[ModuleInfo]] = defaultdict(list)
        for module in self.modules.values():
            if self._grouped(module):
                groups[self.component(module.name)].append(module)
        return dict(sorted(groups.items()))

    def component_edges(self) -> Counter[tuple[str, str]]:
        edges: Counter[tuple[str, str]] = Counter()
        for module in self.modules.values():
            if not self._grouped(module):
                continue
            source = self.component(module.name)
            for target in module.imports:
                other = self.component(target)
                if other != source:
                    edges[(source, other)] += 1
        return edges

    def classes(self) -> dict[str, ClassInfo]:
        found: dict[str, ClassInfo] = {}
        for module in self.modules.values():
            for cls in module.classes:
                found.setdefault(cls.name, cls)
        return found


def _skipped(path: Path, root: Path) -> bool:
    parts = path.relative_to(root).parts
    return any(p in SKIP_DIRS or p.startswith(".") or p in TEST_DIRS for p in parts[:-1])


def _module_name(path: Path, root: Path) -> str | None:
    """Paket zincirinden modül adı: `src/harness/cli/app.py` → `openhood.cli.app`."""
    parts = [path.stem] if path.name != "__init__.py" else []
    folder = path.parent
    while (folder / "__init__.py").is_file() and folder != root:
        parts.insert(0, folder.name)
        folder = folder.parent
    if not parts:
        return None
    if len(parts) == 1 and path.parent != root and not (path.parent / "__init__.py").is_file():
        # paket dışı tek dosya (ör. scripts/x.py): klasör adıyla ayrılır
        parts.insert(0, path.parent.name)
    return ".".join(parts)


def _annotation_names(node: ast.AST | None) -> str:
    return ast.unparse(node) if node is not None else ""


def _class_info(node: ast.ClassDef, module: str) -> ClassInfo:
    methods: list[str] = []
    attributes: dict[str, str] = {}
    for item in node.body:
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            attributes[item.target.id] = _annotation_names(item.annotation)
        elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not item.name.startswith("_"):
                methods.append(item.name)
            if item.name == "__init__":
                params = {a.arg: _annotation_names(a.annotation) for a in item.args.args}
                for sub in ast.walk(item):
                    targets = (
                        sub.targets
                        if isinstance(sub, ast.Assign)
                        else [sub.target]
                        if isinstance(sub, ast.AnnAssign)
                        else []
                    )
                    for target in targets:
                        if (
                            isinstance(target, ast.Attribute)
                            and isinstance(target.value, ast.Name)
                            and target.value.id == "self"
                        ):
                            kind = (
                                _annotation_names(sub.annotation)
                                if isinstance(sub, ast.AnnAssign)
                                else ""
                            )
                            value = getattr(sub, "value", None)
                            if not kind and isinstance(value, ast.Name):
                                kind = params.get(value.id, "")
                            if not kind and isinstance(value, ast.Call):
                                func = _annotation_names(value.func)
                                if func.split(".")[-1][:1].isupper():  # kurucu: Sınıf(...)
                                    kind = func
                            attributes.setdefault(target.attr.lstrip("_"), kind)
    bases = [ast.unparse(b) for b in node.bases]
    return ClassInfo(node.name, module, bases, methods, attributes, node.lineno)


def _resolve(name: str, known: set[str]) -> str | None:
    """`a.b.C` → bilinen en uzun modül öneki."""
    parts = name.split(".")
    for end in range(len(parts), 0, -1):
        candidate = ".".join(parts[:end])
        if candidate in known:
            return candidate
    return None


def collect(root: Path) -> Facts:
    root = root.resolve()
    trees: dict[str, tuple[Path, ast.Module, int]] = {}
    for path in sorted(root.rglob("*.py")):
        if _skipped(path, root):
            continue
        name = _module_name(path, root)
        if name is None:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            continue
        trees[name] = (path, tree, text.count("\n") + 1)
    # Paketli projede paket dışındaki dağınık dosyalar (betikler, test verisi) yapıya girmez;
    # kökteki dosyalar (manage.py, main.py) ve paketsiz proje istisna.
    packaged = {n for n, (path, _, _) in trees.items() if (path.parent / "__init__.py").is_file()}
    if packaged:
        trees = {n: t for n, t in trees.items() if n in packaged or t[0].parent == root}
    known = set(trees)
    tops = {n.split(".")[0] for n in known}
    modules: dict[str, ModuleInfo] = {}
    for name, (path, tree, lines) in trees.items():
        info = ModuleInfo(name, path.relative_to(root).as_posix(), lines)
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    anchor = package.split(".")
                    anchor = anchor[: len(anchor) - node.level + 1] if node.level > 1 else anchor
                    base = ".".join([*anchor, base] if base else anchor)
                targets = [f"{base}.{a.name}" for a in node.names] + [base]
            for target in targets:
                resolved = _resolve(target, known)
                if resolved is not None and resolved != name:
                    info.imports.add(resolved)
                elif target and target.split(".")[0] not in tops:
                    info.external.add(target.split(".")[0])
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                info.classes.append(_class_info(node, name))
            if (
                isinstance(node, ast.If)
                and isinstance(node.test, ast.Compare)
                and ast.unparse(node.test.left) == "__name__"
            ):
                info.main_guard = True
        # Aynı paketin alt modülünü import etmek için `from . import x` biçimi `x`i ekler; üst
        # paketin kendisi (`harness`) bileşen ilişkisi değildir.
        info.imports.discard(name.split(".")[0])
        modules[name] = info
    facts = Facts(root, modules, depth=1)
    for depth in (2, 3, 1):
        facts.depth = depth
        if 3 <= len(facts.components()) <= MAX_COMPONENTS:
            break
    else:
        facts.depth = 2
    return facts


def git(root: Path, *args: str) -> str:
    try:
        done = subprocess.run(
            ["git", *args],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def entry_points(root: Path) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            import tomllib

            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            for name, target in data.get("project", {}).get("scripts", {}).items():
                found.append((name, str(target)))
        except (ImportError, ValueError):
            pass
    return found


def dependencies(root: Path) -> list[str]:
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return []
    try:
        import tomllib

        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (ImportError, ValueError):
        return []
    raw = data.get("project", {}).get("dependencies", [])
    return [re.split(r"[\s<>=!~\[;]", str(d), maxsplit=1)[0] for d in raw]


def deployment_files(root: Path) -> list[str]:
    found: set[str] = set()
    for pattern in DEPLOY_PATTERNS:
        for path in root.glob(pattern):
            if path.is_file() and not _skipped(path, root):
                found.add(path.relative_to(root).as_posix())
    return sorted(found)


def external_packages(facts: Facts) -> list[tuple[str, int]]:
    """Standart kütüphane dışı paketler, import eden modül sayısıyla; eşitlikte ada göre."""
    stdlib: set[str] = set(sys.stdlib_module_names)
    counts = Counter(e for m in facts.modules.values() for e in m.external if e not in stdlib)
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def todo_counts(facts: Facts) -> Counter[str]:
    counts: Counter[str] = Counter()
    for module in facts.modules.values():
        text = (facts.root / module.path).read_text(encoding="utf-8", errors="replace")
        hits = len(re.findall(r"#\s*(TODO|FIXME|XXX|HACK)\b", text))
        if hits:
            counts[facts.component(module.name)] += hits
    return counts


# ------------------------------------------------------------------------------ mermaid


def node_id(name: str) -> str:
    return re.sub(r"\W", "_", name)


def component_diagram(facts: Facts) -> str:
    lines = ["```mermaid", "flowchart LR"]
    for name, mods in facts.components().items():
        total = sum(m.lines for m in mods)
        lines.append(f'    {node_id(name)}["{name}<br/>{len(mods)} modül · {total} satır"]')
    for (source, target), count in sorted(facts.component_edges().items()):
        lines.append(f"    {node_id(source)} -->|{count}| {node_id(target)}")
    lines.append("```")
    return "\n".join(lines)


def _member_type(annotation: str) -> str:
    """Mermaid'in okuyabildiği tip: `list[str]` → `list~str~`; karmaşıksa boş."""
    flat = annotation.replace(" ", "")
    simple = re.fullmatch(r"([\w.]+)(?:\[([\w.]+)\])?", flat)
    if simple is None:
        return ""
    head, inner = simple.groups()
    return f"{head.split('.')[-1]}~{inner.split('.')[-1]}~" if inner else head.split(".")[-1]


def _type_refs(annotation: str, names: set[str]) -> set[str]:
    return {t for t in re.findall(r"[A-Za-z_]\w*", annotation) if t in names}


def class_diagrams(facts: Facts) -> str:
    classes = facts.classes()
    names = set(classes)
    incoming: Counter[str] = Counter()
    for cls in classes.values():
        for base in cls.bases:
            incoming[base.split(".")[-1]] += 2
        for kind in cls.attributes.values():
            for ref in _type_refs(kind, names):
                incoming[ref] += 1
    parts: list[str] = []
    groups = [
        (comp, [c for m in mods for c in m.classes if not c.name.startswith("_")])
        for comp, mods in facts.components().items()
    ]
    groups = [(comp, cls) for comp, cls in groups if cls]
    groups.sort(key=lambda g: -sum(incoming[c.name] + 1 for c in g[1]))
    for comp, members in groups[:MAX_CLASS_DIAGRAMS]:
        members.sort(key=lambda c: (-(incoming[c.name] + len(c.methods)), c.name))
        shown = members[:MAX_CLASSES_PER_DIAGRAM]
        shown_names = {c.name for c in shown}
        lines = [f"#### {comp}", "", "```mermaid", "classDiagram"]
        for cls in shown:
            lines.append(f"    class {cls.name} {{")
            for attr, kind in list(cls.attributes.items())[:4]:
                member = _member_type(kind)
                lines.append(f"        +{attr}: {member}" if member else f"        +{attr}")
            if len(cls.attributes) > 4:
                lines.append(f"        +…{len(cls.attributes) - 4} alan daha")
            for method in cls.methods[:6]:
                lines.append(f"        +{method}()")
            if len(cls.methods) > 6:
                lines.append(f"        +…{len(cls.methods) - 6} metot daha()")
            lines.append("    }")
        # Başka bileşenin sınıfı da ilişkisiyle görünsün: gövdesiz kutu + bileşen etiketi.
        visiting: dict[str, str] = {}
        for cls in shown:
            for base in cls.bases:
                short = re.sub(r"\[.*", "", base).split(".")[-1]
                if short in names:
                    lines.append(f"    {short} <|-- {cls.name}")
                    if short not in shown_names:
                        visiting[short] = facts.component(classes[short].module)
            refs = {r for k in cls.attributes.values() for r in _type_refs(k, names)}
            for ref in sorted(refs - {cls.name}):
                lines.append(f"    {cls.name} --> {ref}")
                if ref not in shown_names:
                    visiting[ref] = facts.component(classes[ref].module)
        for name, comp in sorted(visiting.items()):
            lines.append(f'    class {name}["{name} ({comp})"]')
        lines.append("```")
        hidden = len(members) - len(shown)
        if hidden > 0:
            lines.append(f"\n_{hidden} sınıf daha gösterilmedi (en çok başvurulanlar seçildi)._")
        parts.append("\n".join(lines))
    return "\n\n".join(parts) if parts else "_Sınıf bulunamadı._"


# ------------------------------------------------------------------------------ bloklar


def blocks(facts: Facts) -> dict[str, str]:
    root = facts.root
    commit = git(root, "rev-parse", "--short", "HEAD") or "git yok"
    comps = facts.components()
    edges = facts.component_edges()
    deps = dependencies(root)
    rows: list[str] = []
    for name, mods in comps.items():
        uses = sorted(t for (s, t) in edges if s == name)
        used_by = sorted(s for (s, t) in edges if t == name)
        rows.append(
            f"| `{name}` | {len(mods)} | {sum(m.lines for m in mods)} | "
            f"{', '.join(f'`{u}`' for u in uses) or '—'} | "
            f"{', '.join(f'`{u}`' for u in used_by) or '—'} |"
        )
    component_table = (
        "| Bileşen | Modül | Satır | Kullandıkları | Kullananlar |\n|---|---|---|---|---|\n"
        + "\n".join(rows)
    )
    eps = entry_points(root)
    mains = sorted(m.path for m in facts.modules.values() if m.main_guard)
    deploy_lines = [f"- Komut `{n}` → `{t}`" for n, t in eps]
    deploy_lines += [f"- Doğrudan çalışan modül: `{p}`" for p in mains[:10]]
    deploy_lines += [f"- Dosya: `{p}`" for p in deployment_files(root)]
    third = external_packages(facts)[:15]
    todos = todo_counts(facts)
    log = git(root, "log", "--no-merges", "-n", "15", "--format=%h %ad %s", "--date=short")
    return {
        "header": (
            f"> Koddan üretildi: commit `{commit}`, {date.today().isoformat()}. "
            "`gen` blokları her `archdoc.py write` ile yenilenir; elle düzenleme bloğun dışına."
        ),
        "constraints": ("Bağımlılıklar (pyproject): " + (", ".join(f"`{d}`" for d in deps) or "—")),
        "external-packages": (
            "Kodun import ettiği dış paketler (dış sistemlere köprü adayları): "
            + (", ".join(f"`{n}` ({c})" for n, c in third) or "—")
        ),
        "components": component_diagram(facts) + "\n\n" + component_table,
        "classes": class_diagrams(facts),
        "deployment": "\n".join(deploy_lines)
        or "_Giriş noktası ya da dağıtım dosyası bulunamadı._",
        "git-decisions": "Son commit'ler (karar adayları):\n\n```text\n"
        + (log or "git yok")
        + "\n```",
        "debt": (
            "TODO/FIXME/HACK sayısı: "
            + (", ".join(f"`{c}` {n}" for c, n in sorted(todos.items())) or "yok")
        ),
    }


def write(doc: Path, facts: Facts) -> list[str]:
    text = (
        doc.read_text(encoding="utf-8") if doc.is_file() else TEMPLATE.read_text(encoding="utf-8")
    )
    fresh = blocks(facts)
    changed: list[str] = []

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in fresh:
            return match.group(0)
        if match.group(2).strip() != fresh[name].strip():
            changed.append(name)
        return f"<!-- gen:{name} -->\n{fresh[name]}\n<!-- /gen:{name} -->"

    text = BLOCK.sub(replace, text)
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(text, encoding="utf-8", newline="\n")
    return changed


# ------------------------------------------------------------------------------ doğrulama


def _names(facts: Facts) -> dict[str, str]:
    """Diyagramda geçebilecek kod adı → modül (bileşen, modül, sınıf; küçük harfle)."""
    index: dict[str, str] = {}
    for name, module in facts.modules.items():
        index.setdefault(name.lower(), name)
        index.setdefault(name.split(".")[-1].lower(), name)
        for cls in module.classes:
            index.setdefault(cls.name.lower(), name)
    for comp in facts.components():
        index[comp.lower()] = comp
        index.setdefault(comp.split(".")[-1].lower(), comp)
    return index


def _depends(facts: Facts, source: str, target: str) -> bool:
    """`source` (modül ya da bileşen) `target`'a bağımlı mı (dolaylı değil, doğrudan import)?"""

    def members(name: str) -> list[ModuleInfo]:
        return [
            m for m in facts.modules.values() if m.name == name or m.name.startswith(name + ".")
        ]

    targets = {m.name for m in members(target)}
    if not targets:
        return False
    if any(m.imports & targets for m in members(source)):
        return True
    # bileşen adı düzeyinde: bileşen kenarı varsa yeter
    return (facts.component(source), facts.component(target)) in facts.component_edges()


EDGE = re.compile(
    r"^\s*([\w.]+)(?:\[[^\]]*\]|\([^)]*\)|\{[^}]*\})?\s*(?:-->|-\.->|==>|->>|-->>|-)\s*"
    r"(?:\|[^|]*\|\s*)?([\w.]+)",
)
LABEL = re.compile(r"([\w.]+)\s*[\[({]\"?([^\]\")}<]+)")
PARTICIPANT = re.compile(r"^\s*(?:participant|actor)\s+([\w.]+)(?:\s+as\s+(.+))?$")


def check_diagram(body: str, facts: Facts) -> tuple[list[str], set[str]]:
    """Modelin çizdiği diyagram: (kodda karşılığı olmayan oklar, koddan olmayan adlar)."""
    index = _names(facts)
    labels: dict[str, str] = {}
    for node, label in LABEL.findall(body):
        labels.setdefault(node, label.strip())
    for line in body.splitlines():
        match = PARTICIPANT.match(line)
        if match:
            labels[match.group(1)] = (match.group(2) or match.group(1)).strip()

    def resolve(node: str) -> str | None:
        for candidate in (labels.get(node, ""), node):
            key = candidate.strip().strip('"').split("<br")[0].strip().lower()
            if key in index:
                return index[key]
            if key.replace("_", ".") in index:
                return index[key.replace("_", ".")]
        return None

    problems: list[str] = []
    foreign: set[str] = set()
    for line in body.splitlines():
        if line.strip().startswith(
            ("%%", "class ", "classDiagram", "flowchart", "graph", "sequence")
        ):
            continue
        match = EDGE.match(line)
        if not match:
            continue
        a, b = match.group(1), match.group(2)
        ra, rb = resolve(a), resolve(b)
        for node, resolved in ((a, ra), (b, rb)):
            if resolved is None:
                foreign.add(labels.get(node, node))
        crosses = ra and rb and ra != rb and facts.component(ra) != facts.component(rb)
        if crosses and not _depends(facts, ra, rb) and not _depends(facts, rb, ra):  # type: ignore[arg-type]
            problems.append(f"`{line.strip()}`: `{ra}` ile `{rb}` arasında import yok")
    return problems, foreign


def verify(doc: Path, facts: Facts) -> int:
    if not doc.is_file():
        print(f"HATA: {doc} yok; önce `archdoc.py write {doc}`")
        return 1
    text = doc.read_text(encoding="utf-8")
    errors: list[str] = []
    notes: list[str] = []
    head = git(facts.root, "rev-parse", "--short", "HEAD")
    stamp = re.search(r"commit `(\w+)`", text)
    if head and stamp and stamp.group(1) != head:
        errors.append(f"bayat: doküman `{stamp.group(1)}`ten, HEAD `{head}` → `archdoc.py write`")
    fresh = blocks(facts)
    for name, body in BLOCK.findall(text):
        if name in fresh and name != "header" and body.strip() != fresh[name].strip():
            errors.append(
                f"`gen:{name}` bloğu koddan farklı (elle mi düzenlendi?) → `archdoc.py write`"
            )
    outside = BLOCK.sub("", text)
    starts = list(SECTION.finditer(outside))
    open_questions = 0
    for i, match in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(outside)
        body = outside[match.end() : end]
        title = outside[match.start() : outside.index("\n", match.start())].lstrip("# ")
        content = HINT.sub("", body.split("\n", 1)[1] if "\n" in body else "")
        content = re.sub(r"^#{3,} .*$", "", content, flags=re.MULTILINE).strip()
        open_questions += content.count(OPEN_QUESTION)
        whole = text[text.index(match.group(0)) :]
        generated = bool(BLOCK.search(whole.split("\n## ", 1)[0]))
        if not content and not generated:
            errors.append(f"boş bölüm: {title} (doldur ya da `{OPEN_QUESTION}: …` yaz)")
    for diagram in re.findall(r"```mermaid\n(.*?)```", outside, re.DOTALL):
        problems, foreign = check_diagram(diagram, facts)
        errors += [f"diyagram: {p}" for p in problems]
        if foreign:
            notes.append(
                "koddan olmayan adlar (dış aktör ya da kavram): " + ", ".join(sorted(foreign))
            )
    for line in errors:
        print(f"HATA: {line}")
    for line in notes:
        print(f"not: {line}")
    print(f"{'GEÇTİ' if not errors else 'KALDI'} · {len(errors)} hata · {open_questions} açık soru")
    return 1 if errors else 0


# ------------------------------------------------------------------------------ özet


def summary(facts: Facts) -> str:
    out: list[str] = []
    if not facts.modules:
        return "Python modülü bulunamadı: yapı bölümlerini model kodu okuyarak çıkarır."
    out.append(
        f"# Olgular · {facts.root.name} · {len(facts.modules)} modül · derinlik {facts.depth}"
    )
    out.append("\n## Bileşenler ve bağımlılıklar")
    edges = facts.component_edges()
    for comp, mods in facts.components().items():
        uses = sorted(t for (s, t) in edges if s == comp)
        out.append(f"- {comp} ({len(mods)} modül) → {', '.join(uses) or '—'}")
    out.append("\n## Modüller (satır, sınıflar)")
    for module in sorted(facts.modules.values(), key=lambda m: m.name):
        classes = ", ".join(c.name for c in module.classes[:8])
        out.append(f"- {module.path} ({module.lines}){': ' + classes if classes else ''}")
    out.append("\n## Giriş noktaları")
    out += [f"- {n} → {t}" for n, t in entry_points(facts.root)] or ["- yok"]
    out += [f"- __main__: {m.path}" for m in facts.modules.values() if m.main_guard][:10]
    out.append("\n## Dağıtım/derleme dosyaları")
    out += [f"- {p}" for p in deployment_files(facts.root)] or ["- yok"]
    out.append("\n## Dış paketler (import eden modül sayısı)")
    out.append(", ".join(f"{n} ({c})" for n, c in external_packages(facts)[:20]) or "yok")
    out.append("\n## Son commit'ler")
    out.append(
        git(facts.root, "log", "--no-merges", "-n", "15", "--format=%h %ad %s", "--date=short")
        or "git yok"
    )
    return "\n".join(out)


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to a legacy codepage
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
    if not argv or argv[0] not in {"facts", "write", "check"}:
        print(__doc__)
        return 2
    command, rest = argv[0], argv[1:]
    if command == "facts":
        print(summary(collect(Path(rest[0] if rest else "."))))
        return 0
    if not rest:
        print(f"kullanım: archdoc.py {command} <doküman> [proje]")
        return 2
    doc = Path(rest[0])
    facts = collect(Path(rest[1] if len(rest) > 1 else "."))
    if command == "write":
        existed = doc.is_file()
        changed = write(doc, facts)
        state = "güncellendi" if existed else "şablondan kuruldu"
        print(f"{doc} {state}; değişen bloklar: {', '.join(changed) or 'yok'}")
        return 0
    return verify(doc, facts)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
