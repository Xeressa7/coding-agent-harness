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
from collections.abc import Callable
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
MAX_CLASSES_PER_DIAGRAM = 5
MAX_CLASS_DIAGRAMS = 3
OVERVIEW_CLASSES = 14
MAX_DATA_LISTED = 12
MAX_ATTRS = 4
MAX_METHODS = 3
DATA_BASES = {"NamedTuple", "TypedDict", "Enum", "IntEnum", "StrEnum", "Flag", "BaseModel"}
MAX_HIDDEN_LISTED = 10
MAX_PACKAGE_DEPTH = 3
MAX_PACKAGE_EDGES = 40
TOUR_MODULES = 10
GLOSSARY_TERMS = 15
DOC_WIDTH = 110
NEUTRAL_BASES = {"object", "Protocol", "Generic", "ABC"}  # add no unknown methods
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
    doc: str = ""  # first docstring line
    all_methods: list[str] = field(default_factory=lambda: list[str]())  # incl. private
    composed: set[str] = field(default_factory=lambda: set[str]())  # attrs built in __init__
    data_marker: bool = False  # dataclass / NamedTuple / TypedDict / Enum / pydantic


@dataclass
class ModuleInfo:
    name: str
    path: str
    lines: int
    imports: set[str] = field(default_factory=lambda: set[str]())  # projedeki modüller
    external: set[str] = field(default_factory=lambda: set[str]())  # üst düzey dış paketler
    classes: list[ClassInfo] = field(default_factory=lambda: list[ClassInfo]())
    main_guard: bool = False
    doc: str = ""  # first docstring line
    functions: set[str] = field(default_factory=lambda: set[str]())  # top-level defs
    imported_names: set[str] = field(default_factory=lambda: set[str]())  # `from x import Name`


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

    def fan_in(self) -> Counter[str]:
        """Module → number of other modules importing it."""
        count: Counter[str] = Counter()
        for module in self.modules.values():
            for target in module.imports:
                if target != module.name:
                    count[target] += 1
        return count

    def class_refs(self) -> Counter[str]:
        """Class name → references: imports by name, base classes, annotated attributes."""
        classes = self.classes()
        refs: Counter[str] = Counter()
        for module in self.modules.values():
            for name in module.imported_names:
                found = classes.get(name)
                if found is not None and found.module != module.name:
                    refs[name] += 1
        for cls in classes.values():
            for base in cls.bases:
                short = re.sub(r"\[.*", "", base).split(".")[-1]
                if short in classes and short != cls.name:
                    refs[short] += 1
            for kind in cls.attributes.values():
                for ref in _type_refs(kind, set(classes)) - {cls.name}:
                    refs[ref] += 1
        return refs

    def data_classes(self) -> set[str]:
        """Pure data classes: data marker (or only data bases) and no non-dunder methods."""
        classes = self.classes()
        pure = {
            n for n, c in classes.items() if not any(not m.startswith("__") for m in c.all_methods)
        }
        data = {n for n in pure if classes[n].data_marker}
        changed = True
        while changed:  # subclasses of a data class that add no behavior
            changed = False
            for name in sorted(pure - data):
                bases = [re.sub(r"\[.*", "", b).split(".")[-1] for b in classes[name].bases]
                only_data = all(b in data or b in NEUTRAL_BASES for b in bases)
                if bases and only_data and any(b in data for b in bases):
                    data.add(name)
                    changed = True
        return data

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


def _first_line(doc: str | None) -> str:
    return next((ln.strip() for ln in (doc or "").splitlines() if ln.strip()), "")


def _class_info(node: ast.ClassDef, module: str) -> ClassInfo:
    methods: list[str] = []
    all_methods: list[str] = []
    composed: set[str] = set()
    attributes: dict[str, str] = {}
    for item in node.body:
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            attributes[item.target.id] = _annotation_names(item.annotation)
        elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            all_methods.append(item.name)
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
                                    composed.add(target.attr.lstrip("_"))
                            attributes.setdefault(target.attr.lstrip("_"), kind)
    bases = [ast.unparse(b) for b in node.bases]
    doc = _first_line(ast.get_docstring(node))
    decorators = " ".join(ast.unparse(d) for d in node.decorator_list)
    marker = "dataclass" in decorators or any(
        re.sub(r"\[.*", "", b).split(".")[-1] in DATA_BASES for b in bases
    )
    return ClassInfo(
        node.name,
        module,
        bases,
        methods,
        attributes,
        node.lineno,
        doc,
        all_methods,
        composed,
        marker,
    )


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
                info.imported_names.update(a.name for a in node.names)
            for target in targets:
                resolved = _resolve(target, known)
                if resolved is not None and resolved != name:
                    info.imports.add(resolved)
                elif target and target.split(".")[0] not in tops:
                    info.external.add(target.split(".")[0])
        info.doc = _first_line(ast.get_docstring(tree))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                info.functions.add(node.name)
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


def entry_aliases(root: Path) -> list[tuple[str, str]]:
    """Entry points grouped by target: ("`a` (takma ad: `b`)", target)."""
    grouped: dict[str, list[str]] = {}
    for name, target in entry_points(root):
        grouped.setdefault(target, []).append(name)
    rows: list[tuple[str, str]] = []
    for target, names in grouped.items():
        text = f"`{names[0]}`"
        if len(names) > 1:
            text += " (takma ad: " + ", ".join(f"`{n}`" for n in names[1:]) + ")"
        rows.append((text, target))
    return rows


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


def _box(cls: ClassInfo, data: bool, attrs: int, methods: int) -> list[str]:
    if data:  # data class: name and a field count only
        count = f"        +{len(cls.attributes)} alan" if cls.attributes else ""
        return [f"    class {cls.name} {{", count, "    }"] if count else [f"    class {cls.name}"]
    lines = [f"    class {cls.name} {{"]
    for attr, kind in list(cls.attributes.items())[:attrs]:
        member = _member_type(kind)
        lines.append(f"        +{attr}: {member}" if member else f"        +{attr}")
    if len(cls.attributes) > attrs:
        lines.append(f"        +… +{len(cls.attributes) - attrs} alan")
    lines += [f"        +{m}()" for m in cls.methods[:methods]]
    if len(cls.methods) > methods:
        lines.append(f"        +… +{len(cls.methods) - methods} metot()")
    return [*lines, "    }"] if len(lines) > 1 else [f"    class {cls.name}"]


def _relations(
    cls: ClassInfo, names: set[str], only: set[str] | None = None
) -> list[tuple[str, str]]:
    """(mermaid line, other class) for inheritance, composition and association."""
    found: list[tuple[str, str]] = []
    for base in cls.bases:
        short = re.sub(r"\[.*", "", base).split(".")[-1]
        if short in names and (only is None or short in only):
            found.append((f"    {short} <|-- {cls.name}", short))
    links: dict[str, tuple[str, str]] = {}  # ref → (arrow, attribute)
    for attr, kind in cls.attributes.items():
        arrow = "*--" if attr in cls.composed else "-->"
        for ref in _type_refs(kind, names) - {cls.name}:
            if (only is None or ref in only) and (
                ref not in links or (arrow == "*--" and links[ref][0] != "*--")
            ):
                links[ref] = (arrow, attr)
    found += [
        (f"    {cls.name} {a} {ref} : {attr}", ref) for ref, (a, attr) in sorted(links.items())
    ]
    return found


def class_overview(facts: Facts) -> str:
    """One diagram of the most referenced classes, relations only among them."""
    classes = facts.classes()
    refs = facts.class_refs()
    data = facts.data_classes()
    public = [c for c in classes.values() if not c.name.startswith("_")]
    top = sorted(public, key=lambda c: (-refs[c.name], c.name))[:OVERVIEW_CLASSES]
    chosen = {c.name for c in top}
    lines = ["#### Genel bakış: en çok başvurulan sınıflar", "", "```mermaid", "classDiagram"]
    for cls in sorted(top, key=lambda c: c.name):
        lines += _box(cls, cls.name in data, 3, 4)
    for cls in sorted(top, key=lambda c: c.name):
        lines += [line for line, _ in _relations(cls, set(classes), chosen)]
    lines.append("```")
    return "\n".join(lines)


def class_diagrams(facts: Facts) -> str:
    classes = facts.classes()
    names = set(classes)
    incoming = facts.class_refs()
    data = facts.data_classes()
    if not classes:
        return "_Sınıf bulunamadı._"
    parts: list[str] = [class_overview(facts)]
    groups = [
        (comp, [c for m in mods for c in m.classes if not c.name.startswith("_")])
        for comp, mods in facts.components().items()
    ]
    groups = [(comp, cls) for comp, cls in groups if cls]
    groups.sort(key=lambda g: (-sum(incoming[c.name] + 1 for c in g[1]), g[0]))
    shown_groups = [g for g in groups if any(c.name not in data for c in g[1])]
    for comp, everything in shown_groups[:MAX_CLASS_DIAGRAMS]:
        members = list({c.name: c for c in everything if c.name not in data}.values())
        members.sort(key=lambda c: (-(incoming[c.name] + len(c.methods)), c.name))
        shown = members[:MAX_CLASSES_PER_DIAGRAM]
        shown_names = {c.name for c in shown}
        lines = [f"#### {comp}", "", "```mermaid", "classDiagram"]
        for cls in shown:
            lines += _box(cls, False, MAX_ATTRS, MAX_METHODS)
        lines += [line for cls in shown for line, _ in _relations(cls, names, shown_names)]
        lines.append("```")
        hidden = [c.name for c in members[MAX_CLASSES_PER_DIAGRAM:]]
        if hidden:
            more = (
                f", +{len(hidden) - MAX_HIDDEN_LISTED}" if len(hidden) > MAX_HIDDEN_LISTED else ""
            )
            listed = ", ".join(f"`{n}`" for n in hidden[:MAX_HIDDEN_LISTED]) + more
            lines.append(
                f"\n_{len(hidden)} sınıf daha gösterilmedi (en çok başvurulanlar): {listed}._"
            )
        plain = sorted((c for c in everything if c.name in data), key=lambda c: c.name)
        if plain:
            listed = ", ".join(f"`{c.name}` ({len(c.attributes)})" for c in plain[:MAX_DATA_LISTED])
            more = f", +{len(plain) - MAX_DATA_LISTED}" if len(plain) > MAX_DATA_LISTED else ""
            lines.append(f"\n_Veri sınıfları (alan sayısı): {listed}{more}._")
        parts.append("\n".join(lines))
    skipped = [g[0] for g in groups if g not in shown_groups[:MAX_CLASS_DIAGRAMS]]
    if skipped:
        parts.append(
            f"_{len(skipped)} bileşenin sınıfları ayrıca gösterilmedi: "
            + ", ".join(f"`{c}`" for c in sorted(skipped))
            + "._"
        )
    return "\n\n".join(parts)


def _short(text: str) -> str:
    text = text.replace("|", "\\|").replace("\n", " ")
    return text if len(text) <= DOC_WIDTH else text[: DOC_WIDTH - 1].rstrip() + "…"


def package_of(module: ModuleInfo) -> str:
    """Containing package (directory), cut to MAX_PACKAGE_DEPTH parts."""
    name = module.name if module.path.endswith("__init__.py") else module.name.rpartition(".")[0]
    return ".".join((name or module.name).split(".")[:MAX_PACKAGE_DEPTH])


def package_diagram(facts: Facts) -> str:
    """UML package diagram: nested subgraphs per package, edges = imports between packages."""
    pkg_of = {m.name: package_of(m) for m in facts.modules.values()}
    pkgs = sorted(set(pkg_of.values()))
    children = {p for p in pkgs if any(q.startswith(p + ".") for q in pkgs)}
    own = {p: [m for m in facts.modules.values() if pkg_of[m.name] == p] for p in pkgs}

    def node(pkg: str) -> str:
        return node_id(pkg + "__self" if pkg in children else pkg)

    edges: Counter[tuple[str, str]] = Counter()
    for module in facts.modules.values():
        for target in module.imports:
            a, b = pkg_of[module.name], pkg_of[target]
            if a != b:
                edges[(a, b)] += 1
    kept = sorted(edges.items(), key=lambda item: (-item[1], item[0]))[:MAX_PACKAGE_EDGES]
    lines = ["```mermaid", "flowchart LR"]

    def render(pkg: str, indent: str) -> None:
        mods = own[pkg]
        label = f"{pkg.split('.')[-1]}<br/>{len(mods)} modül"
        if pkg in children:
            lines.append(f'{indent}subgraph {node_id(pkg + "__sg")}["{pkg}"]')
            if mods:
                own_label = f"{pkg.split('.')[-1]} (kendi modülleri)<br/>{len(mods)} modül"
                lines.append(f'{indent}    {node(pkg)}["{own_label}"]')
            for child in pkgs:
                if child.rpartition(".")[0] == pkg:
                    render(child, indent + "    ")
            lines.append(f"{indent}end")
        else:
            lines.append(f'{indent}{node(pkg)}["{label}"]')

    for pkg in pkgs:
        if "." not in pkg:
            render(pkg, "    ")
    for pkg in pkgs:  # packages whose parent has no modules of its own
        if "." in pkg and pkg.rpartition(".")[0] not in own:
            render(pkg, "    ")
    for (a, b), count in sorted(kept):
        lines.append(f"    {node(a)} -->|{count}| {node(b)}")
    lines.append("```")
    text = "\n".join(lines)
    if len(edges) > len(kept):
        text += f"\n\n_{len(edges) - len(kept)} zayıf paket ilişkisi (en az import) gösterilmedi._"
    return text


def tour_block(facts: Facts) -> str:
    """Reading order: entry points, then the most depended-on modules."""
    known = set(facts.modules)
    entries: list[str] = []
    entry_modules: set[str] = set()
    for i, (names, target) in enumerate(entry_aliases(facts.root), 1):
        module = _resolve(target.split(":")[0], known)
        info = facts.modules.get(module or "")
        if module:
            entry_modules.add(module)
        doc = f" — {_short(info.doc)}" if info and info.doc else ""
        entries.append(f"{i}. Komut {names} → `{target}`{doc}")
    for module in sorted(facts.modules.values(), key=lambda m: m.path):
        if module.main_guard and module.name not in entry_modules and len(entries) < 5:
            doc = f" — {_short(module.doc)}" if module.doc else ""
            entries.append(f"{len(entries) + 1}. Doğrudan çalışan `{module.path}`{doc}")
    fan = facts.fan_in()
    ranked = sorted(
        (m for m in facts.modules.values() if fan[m.name] and not m.path.endswith("__init__.py")),
        key=lambda m: (-fan[m.name], m.name),
    )[:TOUR_MODULES]
    out = ["**1. Buradan başla (giriş noktaları):**", ""]
    out += entries or ["_Giriş noktası bulunamadı._"]
    out += ["", "**2. Sonra çok modülün dayandığı yerler (çekirdek):**", ""]
    if ranked:
        out += ["| Sıra | Modül | Kullanan modül | Ne yapar |", "|---|---|---|---|"]
        for i, m in enumerate(ranked, 1):
            out.append(f"| {i} | `{m.name}` | {fan[m.name]} | {_short(m.doc) or '—'} |")
    else:
        out.append("_Modüller arası import yok._")
    return "\n".join(out)


def glossary_block(facts: Facts) -> str:
    """Candidate domain terms: the most referenced classes."""
    refs = facts.class_refs()
    classes = [c for c in facts.classes().values() if not c.name.startswith("_")]
    ranked = sorted(classes, key=lambda c: (-refs[c.name], c.name))[:GLOSSARY_TERMS]
    if not ranked:
        return "_Sınıf bulunamadı: terimleri model koddan çıkarır._"
    rows = [
        "Aday terimler (en çok başvurulan sınıflar; model doğrulayıp 12. bölüme yazar):",
        "",
        "| Terim | Başvuru | Modül | İlk docstring satırı |",
        "|---|---|---|---|",
    ]
    rows += [
        f"| `{c.name}` | {refs[c.name]} | `{c.module}` | {_short(c.doc) or '—'} |" for c in ranked
    ]
    return "\n".join(rows)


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
    mains = sorted(m.path for m in facts.modules.values() if m.main_guard)
    deploy_lines = [f"- Komut {n} → `{t}`" for n, t in entry_aliases(root)]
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
        "packages": package_diagram(facts),
        "tour": tour_block(facts),
        "glossary": glossary_block(facts),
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
SEQ_ARROW = re.compile(r"^\s*([\w.]+)\s*(--?>>|--?>|--?[)x])[+-]?\s*([\w.]+)\s*:\s*(.*)$")
METHOD_CALL = re.compile(r"([A-Za-z_]\w*)\(")
ACTIVITY_MARK = re.compile(r"^\s*%%\s*(?:activity|etkinlik)\b", re.MULTILINE | re.IGNORECASE)
CODE_CALL = re.compile(r"\b([A-Za-z_][\w.]*)\(\)")
PARTICIPANT = re.compile(r"^\s*(?:participant|actor)\s+([\w.]+)(?:\s+as\s+(.+))?$")


def _methods_of(cls: ClassInfo, classes: dict[str, ClassInfo], seen: set[str]) -> set[str] | None:
    """Methods incl. inherited; None when a base class is outside the project (unknown)."""
    seen.add(cls.name)
    found = set(cls.all_methods) | set(cls.attributes)
    for base in cls.bases:
        short = re.sub(r"\[.*", "", base).split(".")[-1]
        if short in seen or short in NEUTRAL_BASES:
            continue
        parent = classes.get(short)
        inherited = _methods_of(parent, classes, seen) if parent else None
        if inherited is None:
            return None
        found |= inherited
    return found


def _ancestor_modules(cls: ClassInfo, classes: dict[str, ClassInfo]) -> set[str]:
    modules, todo, seen = {cls.module}, [cls], {cls.name}
    while todo:
        for base in todo.pop().bases:
            parent = classes.get(re.sub(r"\[.*", "", base).split(".")[-1])
            if parent and parent.name not in seen:
                seen.add(parent.name)
                modules.add(parent.module)
                todo.append(parent)
    return modules


def _code_names(facts: Facts) -> set[str]:
    names: set[str] = set()
    for module in facts.modules.values():
        names |= {module.name.split(".")[-1], *module.functions}
        for cls in module.classes:
            names |= {cls.name, *cls.all_methods}
    return names


def check_activity(body: str, facts: Facts) -> list[str]:
    """`name()` / `Class.method()` in node labels must exist in the code."""
    known = _code_names(facts)
    classes = facts.classes()
    problems: list[str] = []
    for token in sorted(set(CODE_CALL.findall(body))):
        head, _, last = token.rpartition(".")
        owner = classes.get(head.split(".")[-1]) if head else None
        if owner is not None:
            methods = _methods_of(owner, classes, set())
            missing = methods is not None and last not in methods
        else:
            missing = last not in known
        if missing:
            problems.append(f"etkinlik: `{token}()` kodda yok")
    return problems


def check_sequence(
    body: str, facts: Facts, resolve: Callable[[str], str | None], labels: dict[str, str]
) -> list[str]:
    """Arrow `A->>B: m()`: A's module must import B's; `m` must exist on B."""
    classes = facts.classes()
    lower = {c.lower(): c for c in classes}
    module_tails = {m.split(".")[-1].lower() for m in facts.modules}

    def target(node: str) -> tuple[str | None, ClassInfo | None]:
        texts = [labels.get(node, ""), node]
        keys = [t.strip().strip('"').split("<br")[0].strip() for t in texts]
        for key in keys:
            if key in classes:
                return classes[key].module, classes[key]
        found = resolve(node)
        if found is None:
            return None, None
        for key in keys:
            if key.lower() in lower and key.lower() not in module_tails:
                cls = classes[lower[key.lower()]]
                return cls.module, cls
        return found, None

    problems: list[str] = []
    for line in body.splitlines():
        match = SEQ_ARROW.match(line)
        if not match:
            continue
        a, arrow, b, label = match.groups()
        (mod_a, _), (mod_b, cls_b) = target(a), target(b)
        text = line.strip()
        if mod_a in facts.modules and mod_b in facts.modules and mod_a != mod_b:
            related: set[str] = {mod_b} | (_ancestor_modules(cls_b, classes) if cls_b else set())
            reverse = mod_a in facts.modules[mod_b].imports
            if not (facts.modules[mod_a].imports & related) and not reverse:
                problems.append(f"`{text}`: `{mod_a}` modülü `{mod_b}` modülünü import etmiyor")
                continue
        call = METHOD_CALL.search(label)
        if not call or arrow.startswith("--") or mod_b not in facts.modules:
            continue  # dashed arrows are returns; unresolved callee is covered by `not:` notes
        method = call.group(1)
        if cls_b is not None:
            methods = _methods_of(cls_b, classes, set())
            ok = methods is None or method in methods or method == cls_b.name
            owner = f"`{cls_b.name}` sınıfında"
        else:
            info = facts.modules[mod_b]
            allowed = {*info.functions, *info.imported_names}
            for cls in info.classes:
                allowed |= {cls.name, *cls.all_methods}
            ok = method in allowed
            owner = f"`{mod_b}` modülünde"
        if not ok:
            problems.append(f"`{text}`: {owner} `{method}()` yok")
    return problems


def check_diagram(body: str, facts: Facts) -> tuple[list[str], set[str]]:
    """Modelin çizdiği diyagram: (kodda karşılığı olmayan oklar, koddan olmayan adlar)."""
    if ACTIVITY_MARK.search(body):
        return check_activity(body, facts), set()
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
    if body.lstrip().startswith("sequenceDiagram"):
        seen = {p.split("`")[1] for p in problems}
        problems += [
            p for p in check_sequence(body, facts, resolve, labels) if p.split("`")[1] not in seen
        ]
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
        if (
            match.group(1) == "0"
            and "sequenceDiagram" not in content
            and OPEN_QUESTION not in content
        ):
            errors.append(
                f"{title}: ana akış `sequenceDiagram`ı yok (çiz ya da `{OPEN_QUESTION}: …` yaz)"
            )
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
    out += [f"- {n} → {t}" for n, t in entry_aliases(facts.root)] or ["- yok"]
    out += [f"- __main__: {m.path}" for m in facts.modules.values() if m.main_guard][:10]
    out.append("\n## Okuma sırası (çok modülün dayandığı yerler)")
    fan = facts.fan_in()
    top = sorted(
        (m for m in facts.modules.values() if fan[m.name] and not m.path.endswith("__init__.py")),
        key=lambda m: (-fan[m.name], m.name),
    )
    out += [
        f"- {m.name} ({fan[m.name]}){': ' + m.doc if m.doc else ''}" for m in top[:TOUR_MODULES]
    ]
    out.append("\n## Sözlük adayları (en çok başvurulan sınıflar)")
    refs = facts.class_refs()
    public = [c for c in facts.classes().values() if not c.name.startswith("_")]
    cands = sorted(public, key=lambda c: (-refs[c.name], c.name))
    out += [
        f"- {c.name} ({refs[c.name]}){': ' + c.doc if c.doc else ''}"
        for c in cands[:GLOSSARY_TERMS]
    ]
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
