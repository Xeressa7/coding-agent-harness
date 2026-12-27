#!/usr/bin/env python3
"""Proje dokümanının koddan çıkan kısmı: olgular, üretilen bloklar ve doğrulama.

Yalnız standart kütüphane; hangi harness ya da model çalıştırırsa çalıştırsın aynı sonucu verir.

    python3 archdoc.py facts [proje]             koddan çıkan olgular (model okusun)
    python3 archdoc.py write <doküman> [proje]   yoksa şablondan kurar, üretilen blokları yeniler
    python3 archdoc.py check <doküman> [proje]   bayat blok, boş bölüm, kodda olmayan ok
    python3 archdoc.py render <doküman> [çıktı.html] [--project AD] [--pdf]   HTML rapor
    python3 archdoc.py structure [proje]         paketler, import grafı, uçlar, modeller (JSON)

Üretilen bloklar `<!-- gen:ad -->` … `<!-- /gen:ad -->` arasındadır ve her `write`ta baştan
yazılır; dokümanın geri kalanı (kullanıcının cevapları, modelin yazdıkları) hiç değişmez.
Şimdilik Python projelerini çözümler; başka dilde olgular boş döner ve bu söylenir.
"""

from __future__ import annotations

import argparse
import ast
import builtins
import html
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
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
    "wt",
    "worktrees",
    "vendor",
    "arastirma",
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
OVERVIEW_CLASSES = 12
MAX_DATA_LISTED = 12
MAX_ATTRS = 4
MAX_METHODS = 3
DATA_BASES = {"NamedTuple", "TypedDict", "Enum", "IntEnum", "StrEnum", "Flag", "BaseModel"}
MAX_HIDDEN_LISTED = 10
MAX_PACKAGE_DEPTH = 3
MAX_PACKAGE_EDGES = 40
MAX_PACKAGE_NODES = 30
TOUR_MODULES = 10
HUB_FAN_OUT = 4
MAX_HUBS = 5
MAX_DOC_TERMS = 10
MAX_RUN_COMMANDS = 6
GLOSSARY_TERMS = 15
DOC_WIDTH = 110
NEUTRAL_BASES = {"object", "Protocol", "Generic", "ABC"}  # add no unknown methods
ABOUT_TITLE = "Bu doküman hakkında"
SECTION = re.compile(rf"^## (?:(\d+)\. |{ABOUT_TITLE})", re.MULTILINE)
PLACEHOLDER_MARK = "(doldur)"
BLOCK = re.compile(r"^<!-- gen:([\w-]+) -->\n(.*?)^<!-- /gen:\1 -->$", re.DOTALL | re.MULTILINE)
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
    private_methods: list[str] = field(default_factory=lambda: list[str]())  # `_x`, not dunders

    @property
    def qname(self) -> str:
        return f"{self.module}.{self.name}"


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
    trivial: int = 0  # top-level functions that only return a literal / formatted string
    imported_names: set[str] = field(default_factory=lambda: set[str]())  # `from x import Name`
    imported_origins: set[str] = field(default_factory=lambda: set[str]())  # defining `mod.Name`

    @property
    def data_only(self) -> bool:
        """No functions and no class with behavior: constants, tables, plain data."""
        if any(any(not m.startswith("__") for m in c.all_methods) for c in self.classes):
            return False
        return len(self.functions) <= 1 or self.trivial >= 0.8 * len(self.functions)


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

    def entry_modules(self) -> set[str]:
        found = {
            m
            for _, target in entry_points(self.root)
            if (m := _resolve(target.split(":")[0], set(self.modules)))
        }
        return found | {m.name for m in self.modules.values() if m.main_guard}

    def distances(self) -> dict[str, int]:
        """Import distance from the entry points (breadth first); unreachable modules absent."""
        dist = {name: 0 for name in self.entry_modules()}
        queue = sorted(dist)
        while queue:
            current = queue.pop(0)
            for target in sorted(self.modules[current].imports):
                if target not in dist:
                    dist[target] = dist[current] + 1
                    queue.append(target)
        return dist

    def class_weight(self, cls: ClassInfo, refs: Counter[str], dist: dict[str, int]) -> float:
        """Importance of a class: references, closeness to the entry points, behavior."""
        near = 1 / (1 + 0.25 * dist[cls.module]) if cls.module in dist else 0.5
        return (refs[cls.qname] + 1) * near * (1 + min(len(cls.methods), 20) / 20)

    def hubs(self) -> list[ModuleInfo]:
        """Wiring modules: many imports, far fewer importers (entry points and packages aside)."""
        fan = self.fan_in()
        entries = self.entry_modules()
        found = [
            m
            for m in self.modules.values()
            if len(m.imports) >= HUB_FAN_OUT
            and len(m.imports) > 2 * fan[m.name]
            and not m.path.endswith("__init__.py")
            and m.name not in entries
        ]
        return sorted(found, key=lambda m: (-len(m.imports), m.name))[:MAX_HUBS]

    def reading_order(self) -> list[tuple[ModuleInfo, int]]:
        """Modules to read first: fan-in times closeness to the entry points, down-weighted when
        the module is only constants or data. Wiring hubs (high fan-out) are listed apart in
        `hubs`. Returns (module, fan-in)."""
        fan = self.fan_in()
        dist = self.distances()
        hubs = {m.name for m in self.hubs()}

        def score(module: ModuleInfo) -> float:
            near = 1 / (1 + 0.25 * dist[module.name]) if module.name in dist else 0.5
            return fan[module.name] * near * (0.25 if module.data_only else 1.0)

        ranked = sorted(
            (
                m
                for m in self.modules.values()
                if fan[m.name]
                and not m.path.endswith("__init__.py")
                and m.name not in self.entry_modules()
                and m.name not in hubs
            ),
            key=lambda m: (-score(m), m.name),
        )
        return [(m, fan[m.name]) for m in ranked]

    @cached_property
    def by_name(self) -> dict[str, list[ClassInfo]]:
        found: dict[str, list[ClassInfo]] = defaultdict(list)
        for module in self.modules.values():
            for cls in module.classes:
                found[cls.name].append(cls)
        return dict(found)

    def classes(self) -> dict[str, ClassInfo]:
        """Qualified name (`module.Class`) → class."""
        return {c.qname: c for m in self.modules.values() for c in m.classes}

    def pick(self, candidates: list[ClassInfo], module: str | None) -> ClassInfo | None:
        """One class out of same-named ones: the one `module` is or imports; else ambiguous."""
        if len(candidates) <= 1:
            return candidates[0] if candidates else None
        info = self.modules.get(module or "")
        near = [c for c in candidates if info and (c.module == module or c.module in info.imports)]
        return near[0] if len(near) == 1 else None

    def resolve_ref(
        self, text: str, module: str | None, exclude: ClassInfo | None = None
    ) -> ClassInfo | None:
        """Type or base expression → project class (None: external, unknown or ambiguous)."""
        qualifier, _, name = re.sub(r"\[.*", "", text).strip().rpartition(".")
        found = [c for c in self.by_name.get(name, []) if c is not exclude]
        if qualifier:
            tail = qualifier.split(".")[-1]
            found = [c for c in found if c.module == qualifier or c.module.split(".")[-1] == tail]
        return self.pick(found, module)

    def type_classes(self, annotation: str, cls: ClassInfo) -> list[ClassInfo]:
        """Project classes named in an annotation, in order, without duplicates or `cls`."""
        out: dict[str, ClassInfo] = {}
        for token in re.findall(r"[A-Za-z_][\w.]*", annotation):
            found = self.resolve_ref(token, cls.module)
            if found is not None and found is not cls:
                out.setdefault(found.qname, found)
        return list(out.values())

    def class_refs(self) -> Counter[str]:
        """Qualified class name → references: imports by name, base classes, attributes."""
        classes = self.classes()
        refs: Counter[str] = Counter()
        for module in self.modules.values():
            for origin in module.imported_origins:
                found = classes.get(origin)
                if found is not None and found.module != module.name:
                    refs[origin] += 1
        for cls in classes.values():
            for base in cls.bases:
                parent = self.resolve_ref(base, cls.module, exclude=cls)
                if parent is not None:
                    refs[parent.qname] += 1
            for kind in cls.attributes.values():
                for other in self.type_classes(kind, cls):
                    refs[other.qname] += 1
        return refs

    def data_classes(self) -> set[str]:
        """Qualified names of pure data classes: data marker (or data bases), no behavior."""
        classes = self.classes()
        pure = {
            n for n, c in classes.items() if not any(not m.startswith("__") for m in c.all_methods)
        }
        data = {
            n
            for n in pure
            if classes[n].data_marker and not _is_enum(classes[n])  # enums keep their box
        }
        changed = True
        while changed:  # subclasses of a data class that add no behavior
            changed = False
            for name in sorted(pure - data):
                cls = classes[name]
                parents: list[str | None] = []
                for base in cls.bases:
                    if re.sub(r"\[.*", "", base).split(".")[-1] in NEUTRAL_BASES:
                        continue
                    found = self.resolve_ref(base, cls.module, exclude=cls)
                    parents.append(found.qname if found else None)
                if parents and all(q in data for q in parents):
                    data.add(name)
                    changed = True
        return data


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


def _python_files(root: Path) -> list[Path]:
    """Every `.py` file outside skipped, hidden and linked folders, in path order."""
    found: list[Path] = []
    for folder, dirs, files in _walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        found += [folder / name for name in files if name.endswith(".py")]
    return sorted(found, key=lambda p: p.relative_to(root).as_posix())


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


def _safe_read_text(root: Path, path: Path) -> str:
    """Read a project file only when it is a plain file inside the project; never opens a FIFO
    or a symlink that leads elsewhere."""
    resolved = _safe_path(root, path)
    if resolved is None:
        return ""
    try:
        return resolved.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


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
    private_methods: list[str] = []
    all_methods: list[str] = []
    composed: set[str] = set()
    attributes: dict[str, str] = {}
    for item in node.body:
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            name = item.target.id
            if name.startswith("__") and name.endswith("__"):
                continue  # __slots__, __all__ …
            attributes[name] = _annotation_names(item.annotation)
        elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            all_methods.append(item.name)
            if not item.name.startswith("_"):
                methods.append(item.name)
            elif not item.name.endswith("__"):
                private_methods.append(item.name)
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
                            and not (target.attr.startswith("__") and target.attr.endswith("__"))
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
                                    composed.add(target.attr)
                            attributes.setdefault(target.attr, kind)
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
        private_methods,
    )


def _is_trivial(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Body is one `return` of a literal, an f-string or a `.format()`: text/table helper."""
    body = [
        n for n in node.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))
    ]
    if len(body) != 1 or not isinstance(body[0], ast.Return) or body[0].value is None:
        return False
    value = body[0].value
    if isinstance(value, ast.Call):
        return isinstance(value.func, ast.Attribute) and value.func.attr in {"format", "join"}
    return isinstance(
        value, (ast.Constant, ast.JoinedStr, ast.Tuple, ast.List, ast.Dict, ast.BinOp, ast.Name)
    )


def _absolute_base(node: ast.ImportFrom, package: str) -> str:
    base = node.module or ""
    if node.level:
        anchor = package.split(".")
        anchor = anchor[: len(anchor) - node.level + 1] if node.level > 1 else anchor
        base = ".".join([*anchor, base] if base else anchor)
    return base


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
    for path in _python_files(root):
        if _skipped(path, root) or _safe_path(root, path) is None:
            continue
        name = _module_name(path, root)
        if name is None:
            continue
        try:
            text = _safe_read_text(root, path)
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
    # Re-exports: module → {local name: (source module, original name)}, plus defined names.
    reexports: dict[str, dict[str, tuple[str, str]]] = defaultdict(dict)
    defined: dict[str, set[str]] = {}
    for name, (path, tree, _) in trees.items():
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        defined[name] = {
            n.name
            for n in tree.body
            if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                base = _absolute_base(node, package)
                if base in known:
                    for alias in node.names:
                        reexports[name][alias.asname or alias.name] = (base, alias.name)

    def origin(module: str, member: str, depth: int = 0) -> str:
        """Module that actually defines `member`, following `from .x import member` chains."""
        if member in defined.get(module, set()) or depth > 6:
            return module
        source = reexports.get(module, {}).get(member)
        return origin(source[0], source[1], depth + 1) if source else module

    modules: dict[str, ModuleInfo] = {}
    for name, (path, tree, lines) in trees.items():
        info = ModuleInfo(name, path.relative_to(root).as_posix(), lines)
        package = name if path.name == "__init__.py" else name.rpartition(".")[0]
        top_defined: set[str] = set()
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = _absolute_base(node, package)
                targets = [f"{base}.{a.name}" for a in node.names] + [base]
                info.imported_names.update(a.name for a in node.names)
                if base in known:
                    for alias in node.names:
                        source = origin(base, alias.name)
                        if source != base and source != name:
                            info.imports.add(source)  # the defining module, not just the package
                        if alias.name in defined.get(source, set()):
                            info.imported_origins.add(f"{source}.{alias.name}")
                            if source == name.split(".")[0]:
                                top_defined.add(source)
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
                info.trivial += _is_trivial(node)
            if isinstance(node, ast.ClassDef):
                info.classes.append(_class_info(node, name))
            if (
                isinstance(node, ast.If)
                and isinstance(node.test, ast.Compare)
                and ast.unparse(node.test.left) == "__name__"
            ):
                info.main_guard = True
        # Aynı paketin alt modülünü import etmek için `from . import x` biçimi `x`i ekler; üst
        # paketin kendisi (`harness`) bileşen ilişkisi değildir (tanımlayan modül kalır).
        info.imports.discard(name.split(".")[0])
        info.imports.discard(name)
        info.imports |= top_defined - {name}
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
    text = _safe_read_text(root, pyproject)
    if text:
        try:
            import tomllib

            data = tomllib.loads(text)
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
    data_text = _safe_read_text(root, root / "pyproject.toml")
    if not data_text:
        return []
    try:
        import tomllib

        data = tomllib.loads(data_text)
    except (ImportError, ValueError):
        return []
    raw = data.get("project", {}).get("dependencies", [])
    return [re.split(r"[\s<>=!~\[;]", str(d), maxsplit=1)[0] for d in raw]


def deployment_files(root: Path) -> list[str]:
    found: set[str] = set()
    for pattern in DEPLOY_PATTERNS:
        for path in root.glob(pattern):
            if _safe_path(root, path) is not None and not _skipped(path, root):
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
        text = _safe_read_text(facts.root, facts.root / module.path)
        hits = len(re.findall(r"#\s*(TODO|FIXME|XXX|HACK)\b", text))
        if hits:
            counts[facts.component(module.name)] += hits
    return counts


# ------------------------------------------------------------------------------ mermaid


def node_id(name: str) -> str:
    """Mermaid-safe id: prefixed (no `end`/`graph` clashes), dots encoded so a.b != a_b."""
    return "n_" + re.sub(r"\W", "_", name.replace(".", "__"))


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


def _ident(facts: Facts, cls: ClassInfo) -> tuple[str, str]:
    """Mermaid class id and its declaration; same-named classes get a module-qualified id."""
    if len(facts.by_name.get(cls.name, [])) <= 1:
        return cls.name, f"class {cls.name}"
    ident = f"{cls.name}_{cls.module.replace('.', '_')}"
    return ident, f'class {ident}["{cls.name} ({cls.module})"]'


def _box(facts: Facts, cls: ClassInfo, attrs: int, methods: int) -> list[str]:
    head = "    " + _ident(facts, cls)[1]
    lines = [head + " {"]
    for attr, kind in list(cls.attributes.items())[:attrs]:
        member = _member_type(kind)
        sign = "-" if attr.startswith("_") else "+"
        lines.append(f"        {sign}{attr}: {member}" if member else f"        {sign}{attr}")
    if len(cls.attributes) > attrs:
        lines.append(f"        +… +{len(cls.attributes) - attrs} alan")
    every = [("+", m) for m in cls.methods] + [("-", m) for m in cls.private_methods]
    lines += [f"        {sign}{m}()" for sign, m in every[:methods]]
    if len(every) > methods:
        lines.append(f"        +… +{len(every) - methods} metot()")
    return [*lines, "    }"] if len(lines) > 1 else [head]


STEREOTYPES = (
    ("interface", {"Protocol"}),
    ("abstract", {"ABC"}),
    ("enumeration", {"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag"}),
)
COMPOSITION_NOTE = "_bileşim: `__init__` içinde oluşturulan alan (sezgisel)._"
MANY_TYPES = {
    "list", "set", "frozenset", "deque", "sequence", "iterable", "collection",
    "mutablesequence", "abstractset", "mutableset",
}  # fmt: skip
MAP_TYPES = {"dict", "mapping", "mutablemapping", "defaultdict", "ordereddict"}


def _is_enum(cls: ClassInfo) -> bool:
    kinds = {re.sub(r"\[.*", "", b).split(".")[-1] for b in cls.bases}
    return bool(kinds & dict(STEREOTYPES)["enumeration"])


def stereotype_lines(facts: Facts, classes: list[ClassInfo]) -> list[str]:
    """`<<interface>>` for Protocol, `<<abstract>>` for ABC, `<<enumeration>>` for Enum."""
    lines: list[str] = []
    for cls in sorted(classes, key=lambda c: c.qname):
        kinds = {re.sub(r"\[.*", "", b).split(".")[-1] for b in cls.bases}
        for label, names in STEREOTYPES:
            if kinds & names:
                lines.append(f"    <<{label}>> {_ident(facts, cls)[0]}")
                break
    return lines


def _mentions(node: ast.AST, name: str) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id == name:
            return True
        if isinstance(sub, ast.Attribute) and sub.attr == name:
            return True
        if (
            isinstance(sub, ast.Constant)
            and isinstance(sub.value, str)
            and re.search(rf"\b{re.escape(name)}\b", sub.value)
        ):
            return True
    return False


def _multiplicity(node: ast.AST, name: str) -> str:
    """`"*"` for a collection of `name`, `"0..1"` for an optional one, else empty."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            return _multiplicity(ast.parse(node.value, mode="eval").body, name)
        except SyntaxError:
            return ""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        operands: list[ast.AST] = []
        todo: list[ast.AST] = [node]
        while todo:
            cur = todo.pop(0)
            if isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.BitOr):
                todo += [cur.left, cur.right]
            else:
                operands.append(cur)
        return _union(operands, name)
    if isinstance(node, ast.Subscript):
        base = ast.unparse(node.value).split(".")[-1].lower()
        inner = node.slice
        parts = list(inner.elts) if isinstance(inner, ast.Tuple) else [inner]
        if base == "optional":
            return _union([*parts, ast.Constant(None)], name)
        if base == "union":
            return _union(parts, name)
        if base in MANY_TYPES and any(_mentions(p, name) for p in parts):
            return "*"
        if base == "tuple":  # only the homogeneous `tuple[X, ...]` is a collection
            homogeneous = len(parts) == 2 and isinstance(parts[1], ast.Constant)
            if homogeneous and parts[1].value is Ellipsis and _mentions(parts[0], name):  # type: ignore[attr-defined]
                return "*"
            return ""
        if base in MAP_TYPES and len(parts) == 2 and _mentions(parts[1], name):
            return "*"
        for part in parts:  # Annotated[...], Final[...], ClassVar[...]
            if base in {"annotated", "final", "classvar"} and (found := _multiplicity(part, name)):
                return found
    return ""


def _union(operands: list[ast.AST], name: str) -> str:
    optional = any(isinstance(o, ast.Constant) and o.value is None for o in operands)
    found = [_multiplicity(o, name) for o in operands]
    if "*" in found:
        return "*"
    if optional and any(_mentions(o, name) for o in operands):
        return "0..1"
    return ""


def multiplicity(annotation: str, name: str) -> str:
    try:
        return _multiplicity(ast.parse(annotation, mode="eval").body, name)
    except SyntaxError:
        return ""


def _relations(facts: Facts, cls: ClassInfo, only: set[str] | None = None) -> list[str]:
    """Mermaid lines for inheritance, composition and association (qualified `only` filter)."""
    me = _ident(facts, cls)[0]
    found: list[str] = []
    for base in cls.bases:
        parent = facts.resolve_ref(base, cls.module, exclude=cls)
        if parent is not None and (only is None or parent.qname in only):
            found.append(f"    {_ident(facts, parent)[0]} <|-- {me}")
    links: set[tuple[str, str, str]] = set()  # (target qname, arrow, attribute)
    targets: dict[str, ClassInfo] = {}
    for attr, kind in cls.attributes.items():
        arrow = "*--" if attr in cls.composed else "-->"
        for other in facts.type_classes(kind, cls):
            if only is None or other.qname in only:
                links.add((other.qname, arrow, attr))
                targets[other.qname] = other
    for qname, arrow, attr in sorted(links):  # one relation per attribute
        other = targets[qname]
        many = multiplicity(cls.attributes[attr], other.name)
        target = f'"{many}" {_ident(facts, other)[0]}' if many else _ident(facts, other)[0]
        found.append(f"    {me} {arrow} {target} : {attr}")
    return found


def class_overview(facts: Facts) -> str:
    """One diagram of the most referenced behavior classes, relations only among them."""
    refs = facts.class_refs()
    data = facts.data_classes()
    public = [c for c in facts.classes().values() if not c.name.startswith("_")]
    behavior = [c for c in public if c.qname not in data]
    dist = facts.distances()
    top = sorted(behavior, key=lambda c: (-facts.class_weight(c, refs, dist), c.qname))[
        :OVERVIEW_CLASSES
    ]
    chosen = {c.qname for c in top}
    lines = [
        "#### Genel bakış: en çok başvurulan sınıflar (yalnız adlar ve ilişkiler)",
        "",
        "```mermaid",
        "classDiagram",
        "    direction TB",
    ]
    owner = {
        c.qname: comp for comp, mods in facts.components().items() for m in mods for c in m.classes
    }
    clusters: dict[str, list[ClassInfo]] = defaultdict(list)
    for cls in top:
        clusters[owner.get(cls.qname, "")].append(cls)
    for comp in sorted(clusters):
        group = sorted(clusters[comp], key=lambda c: c.qname)
        if comp:
            space = "ns_" + re.sub(r"\W", "_", comp)  # never equal to a class name
            lines.append(f"    namespace {space} {{")
            lines += [f"        {_ident(facts, c)[1]}" for c in group]
            lines.append("    }")
        else:
            lines += [f"    {_ident(facts, c)[1]}" for c in group]
    lines += stereotype_lines(facts, top)
    for cls in sorted(top, key=lambda c: c.qname):
        lines += _relations(facts, cls, chosen)
    lines += ["```", "", COMPOSITION_NOTE]
    return "\n".join(lines)


def class_diagrams(facts: Facts) -> str:
    incoming = facts.class_refs()
    data = facts.data_classes()
    if not facts.classes():
        return "_Sınıf bulunamadı._"
    parts: list[str] = [class_overview(facts)]
    groups = [
        (comp, [c for m in mods for c in m.classes if not c.name.startswith("_")])
        for comp, mods in facts.components().items()
    ]
    groups = [(comp, cls) for comp, cls in groups if cls]
    groups.sort(key=lambda g: (-sum(incoming[c.qname] + 1 for c in g[1]), g[0]))
    shown_groups = [g for g in groups if any(c.qname not in data for c in g[1])]
    for comp, everything in shown_groups[:MAX_CLASS_DIAGRAMS]:
        members = [c for c in everything if c.qname not in data]
        members.sort(key=lambda c: (-(incoming[c.qname] + len(c.methods)), c.qname))
        shown = members[:MAX_CLASSES_PER_DIAGRAM]
        shown_names = {c.qname for c in shown}
        lines = [f"#### {comp}", "", "```mermaid", "classDiagram"]
        for cls in shown:
            lines += _box(facts, cls, MAX_ATTRS, MAX_METHODS)
        lines += stereotype_lines(facts, shown)
        lines += [line for cls in shown for line in _relations(facts, cls, shown_names)]
        lines += ["```", "", COMPOSITION_NOTE]
        hidden = [c.name for c in members[MAX_CLASSES_PER_DIAGRAM:]]
        if hidden:
            more = (
                f", +{len(hidden) - MAX_HIDDEN_LISTED}" if len(hidden) > MAX_HIDDEN_LISTED else ""
            )
            listed = ", ".join(f"`{n}`" for n in hidden[:MAX_HIDDEN_LISTED]) + more
            lines.append(
                f"\n_{len(hidden)} sınıf daha gösterilmedi (en çok başvurulanlar): {listed}._"
            )
        plain = sorted((c for c in everything if c.qname in data), key=lambda c: c.qname)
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


def markdown_safe(text: str) -> str:
    """Code-derived prose for Markdown: raw HTML and link/image syntax become inert text.
    Single-backtick spans without `<`, `>` or `&` stay readable; anything else is escaped."""
    parts = re.split(r"((?<!`)`[^`\n<>&]*`(?!`))", text)
    return "".join(
        part
        if i % 2
        else part.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("[", "\\[")
        .replace("]", "\\]")
        for i, part in enumerate(parts)
    )


def _short(text: str) -> str:
    text = text.replace("\n", " ")
    text = text if len(text) <= DOC_WIDTH else text[: DOC_WIDTH - 1].rstrip() + "…"
    return markdown_safe(text).replace("|", "\\|")


def package_of(module: ModuleInfo, depth: int = MAX_PACKAGE_DEPTH) -> str:
    """Containing package (directory), cut to `depth` parts."""
    name = module.name if module.path.endswith("__init__.py") else module.name.rpartition(".")[0]
    return ".".join((name or module.name).split(".")[:depth])


def package_graph(facts: Facts) -> tuple[dict[str, str], list[str], Counter[tuple[str, str]]]:
    """Module → package, package list (deep as the node limit allows) and import counts."""
    pkg_of: dict[str, str] = {}
    pkgs: list[str] = []
    for depth in range(MAX_PACKAGE_DEPTH, 0, -1):  # shallower until the node count fits
        pkg_of = {m.name: package_of(m, depth) for m in facts.modules.values()}
        pkgs = sorted(set(pkg_of.values()))
        if len(pkgs) <= MAX_PACKAGE_NODES:
            break
    edges: Counter[tuple[str, str]] = Counter()
    for module in facts.modules.values():
        for target in module.imports:
            a, b = pkg_of[module.name], pkg_of[target]
            if a != b:
                edges[(a, b)] += 1
    return pkg_of, pkgs, edges


def import_cycles(edges: Counter[tuple[str, str]]) -> list[list[str]]:
    """Strongly connected groups (Tarjan) of two or more nodes, each sorted, in name order."""
    graph: dict[str, list[str]] = defaultdict(list)
    for a, b in sorted(edges):
        graph[a].append(b)
        graph.setdefault(b, [])
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    found: list[list[str]] = []

    def visit(node: str) -> None:
        index[node] = low[node] = len(index)
        stack.append(node)
        on_stack.add(node)
        for nxt in graph[node]:
            if nxt not in index:
                visit(nxt)
                low[node] = min(low[node], low[nxt])
            elif nxt in on_stack:
                low[node] = min(low[node], index[nxt])
        if low[node] == index[node]:
            group: list[str] = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                group.append(member)
                if member == node:
                    break
            if len(group) > 1:
                found.append(sorted(group))

    for node in sorted(graph):
        if node not in index:
            visit(node)
    return sorted(found)


def cycle_description(group: list[str], edges: Counter[tuple[str, str]]) -> str:
    """`a` ↔ `b` (a→b 3, b→a 1): the import counts along the cycle's own edges."""
    arrows = [
        f"{a.split('.')[-1]}→{b.split('.')[-1]} {edges[(a, b)]}"
        for a in group
        for b in group
        if edges[(a, b)]
    ]
    return " ↔ ".join(f"`{n}`" for n in group) + f" ({', '.join(arrows)})"


def package_diagram(facts: Facts) -> str:
    """UML package diagram: nested subgraphs per package, edges = imports between packages."""
    pkg_of, pkgs, edges = package_graph(facts)
    children = {p for p in pkgs if any(q.startswith(p + ".") for q in pkgs)}
    own: dict[str, list[ModuleInfo]] = defaultdict(list)
    for module in facts.modules.values():
        own[pkg_of[module.name]].append(module)

    def node(pkg: str) -> str:
        return node_id(pkg + "__self" if pkg in children else pkg)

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
        lines.append(f"    {node(a)} -.->|«import» {count}| {node(b)}")
    cycles = import_cycles(edges)
    if cycles:
        lines.append("    classDef cycle fill:#fde8e8,stroke:#c0392b,stroke-width:2px")
        members = sorted({node(p) for group in cycles for p in group})
        lines.append(f"    class {','.join(members)} cycle")
    lines.append("```")
    text = "\n".join(lines)
    if len(edges) > len(kept):
        text += f"\n\n_{len(edges) - len(kept)} zayıf paket ilişkisi (en az import) gösterilmedi._"
    for group in cycles:
        text += f"\n\n_Import döngüsü (kırmızı kutular): {cycle_description(group, edges)}._"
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
    ranked = facts.reading_order()[:TOUR_MODULES]
    out = ["**1. Buradan başla (giriş noktaları):**", ""]
    out += entries or ["_Giriş noktası bulunamadı._"]
    out += ["", "**2. Sonra çekirdek: giriş noktasına yakın, çok modülün dayandığı yerler:**", ""]
    if ranked:
        out += ["| Sıra | Modül | Kullanan | Kullandığı | Ne yapar |", "|---|---|---|---|---|"]
        for i, (m, count) in enumerate(ranked, 1):
            out.append(
                f"| {i} | `{m.name}` | {count} | {len(m.imports)} | {_short(m.doc) or '—'} |"
            )
    else:
        out.append("_Modüller arası import yok._")
    hubs = facts.hubs()
    if hubs:
        fan = facts.fan_in()
        out += [
            "",
            "**Bağlantı merkezleri** (çok modülü birbirine bağlar, kendisine az modül dayanır; "
            "ayrıntısı sonra okunur):",
            "",
            "| Modül | Kullandığı | Kullanan | Ne yapar |",
            "|---|---|---|---|",
        ]
        out += [
            f"| `{m.name}` | {len(m.imports)} | {fan[m.name]} | {_short(m.doc) or '—'} |"
            for m in hubs
        ]
    return "\n".join(out)


DOC_FILES = ("README.md", "AGENTS.md")
STOP_TERMS = {
    "The", "This", "That", "These", "With", "Bu", "Her", "Bir", "Ancak", "Ama", "Ayrıca", "Yani",
    "Not", "NOT", "TODO", "True", "False", "None", "Python", "Markdown", "Git", "GitHub",
}  # fmt: skip
KEY_NAMES = {
    "ctrl",
    "control",
    "enter",
    "return",
    "shift",
    "alt",
    "tab",
    "esc",
    "escape",
    "cmd",
    "command",
    "option",
    "fn",
    "space",
    "backspace",
    "delete",
    "home",
    "end",
    "pgup",
    "pgdn",
    "up",
    "down",
    "left",
    "right",
    "click",
    "f1",
    "f2",
    "f3",
    "f4",
    "f5",
    "f6",
    "f7",
    "f8",
    "f9",
    "f10",
    "f11",
    "f12",
    "win",
    "meta",
    "super",
}  # keyboard keys are UI tokens, not domain terms
SENTENCE_END = ".!?:#>|-*0123456789"


def doc_texts(root: Path) -> dict[str, str]:
    """README.md, AGENTS.md and docs/*.md without code fences and HTML comments."""
    paths = [root / n for n in DOC_FILES] + sorted((root / "docs").glob("*.md"))
    texts: dict[str, str] = {}
    for path in paths:
        if path.is_file():
            raw = _safe_read_text(root, path)
            if "<!-- gen:" in raw:  # a generated architecture doc (maybe the target itself)
                continue
            raw = re.sub(r"```.*?```", "", raw, flags=re.DOTALL)
            texts[path.relative_to(root).as_posix()] = re.sub(
                r"<!--.*?-->", "", raw, flags=re.DOTALL
            )
    return texts


def phrases_max(phrases: dict[str, int], word: str) -> int:
    """Highest count among the multi-word terms that contain `word`."""
    return max((n for p, n in phrases.items() if word in p.split()), default=0)


def doc_terms(root: Path) -> list[tuple[str, int, list[str]]]:
    """Domain terms in project docs: `backticked`, **bold**, CamelCase and mid-sentence
    Capitalised words, seen at least twice. Returns (term, count, files), most frequent first."""
    count: Counter[str] = Counter()
    where: dict[str, set[str]] = defaultdict(set)
    for name, text in doc_texts(root).items():
        found: list[str] = re.findall(r"`([A-Za-z][\w-]{2,30})`", text)
        found += [b.strip() for b in re.findall(r"\*\*([^*\n`|]{3,40})\*\*", text)]
        found += re.findall(r"\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b", text)
        for match in re.finditer(r"\b[A-ZÇĞİÖŞÜ][a-zçğıöşü]{3,}\b", text):
            before = text[: match.start()].rstrip(" \t")
            previous = before.rsplit(None, 1)[-1] if before else ""
            if (
                before
                and before[-1] not in SENTENCE_END
                and not before.endswith("\n")
                and not previous[:1].isupper()  # second word of a phrase
            ):
                found.append(match.group(0))
        for term in dict.fromkeys(found):
            if term in STOP_TERMS or re.search(r"\.(md|py|toml|json|txt)$", term):
                continue
            if all(part.strip().lower() in KEY_NAMES for part in re.split(r"[+\s/-]+", term)):
                continue  # `Ctrl`, `Ctrl+C`, `Shift Tab`
            # a bold phrase counts wherever it is written, not only where it is bold
            count[term] += text.count(term) if " " in term else found.count(term)
            where[term].add(name)
    phrases = {t: n for t, n in count.items() if " " in t}
    words = {w: n for t, n in phrases.items() for w in t.split()}  # words of a taken-whole phrase
    rows = [
        (t, n, sorted(where[t]))
        for t, n in count.items()
        if n >= 2 and not (" " not in t and t in words and n <= phrases_max(phrases, t))
    ]
    return sorted(rows, key=lambda r: (-r[1], r[0]))


def glossary_block(facts: Facts) -> str:
    """Candidate domain terms: the most referenced classes, then terms from the project docs."""
    refs = facts.class_refs()
    classes = [c for c in facts.classes().values() if not c.name.startswith("_")]
    ranked = sorted(classes, key=lambda c: (-refs[c.qname], c.qname))[:GLOSSARY_TERMS]
    known = {c.name.lower() for c in classes}
    terms = [r for r in doc_terms(facts.root) if r[0].lower() not in known][:MAX_DOC_TERMS]
    if not ranked and not terms:
        return "_Sınıf bulunamadı: terimleri model koddan çıkarır._"
    rows = [
        "Aday terimler (en çok başvurulan sınıflar ve belgelerde en az iki kez geçen terimler; "
        "model doğrulayıp 12. bölüme yazar):",
        "",
        "| Terim | Başvuru | Modül / belge | İlk docstring satırı |",
        "|---|---|---|---|",
    ]
    rows += [
        f"| `{c.name}` | {refs[c.qname]} | `{c.module}` | {_short(c.doc) or '—'} |" for c in ranked
    ]
    rows += [
        f"| `{term}` (belge) | {n} | {', '.join(f'`{f}`' for f in files)} | — |"
        for term, n, files in terms
    ]
    return "\n".join(rows)


# ------------------------------------------------------------------------------ çalıştır ve test et

RUN_WORDS = re.compile(r"\b(run|test|pytest|start|serve|dev|build|install|sync|up)\b|\s-m\s")
RUN_TOOLS = re.compile(
    r"(?:uv|pip3?|python3?|pytest|npm|npx|pnpm|yarn|make|mvn|\./gradlew|gradle|go|cargo|"
    r"docker(?:-compose)?|just|poetry|tox)\s+\S.*"
)
SHELL_FENCES = {"", "sh", "bash", "shell", "console", "powershell", "ps1", "pwsh", "cmd", "zsh"}
SUBCOMMANDS = {  # tools whose next word must be a real subcommand (not prose or code)
    "go": r"run|test|build|install|generate|vet|mod|get",
    "cargo": r"run|test|build|install|check",
    "docker": r"compose|run|build|up",
    "uv": r"run|sync|pip|tool|build|venv",
    "pip": r"install",
    "pip3": r"install",
    "poetry": r"install|run|build",
    "python": r"-m|\S+\.py",
    "python3": r"-m|\S+\.py",
}
FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([^\s`{]*)")


def fence_lines(text: str) -> list[tuple[str, str]]:
    """(info word, line) for every line inside a fenced block (``` or ~~~, any closing length)."""
    found: list[tuple[str, str]] = []
    fence: str | None = None
    info = ""
    for line in text.splitlines():
        if fence is None:
            opened = FENCE_OPEN.match(line)
            if opened:
                fence, info = opened.group(1), opened.group(2).lower()
            continue
        if re.match(rf"^ {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}\s*$", line):
            fence = None
        else:
            found.append((info, line))
    return found


def readme_commands(root: Path) -> list[str]:
    """Run/test/install commands in shell-type README fences, in order, without duplicates."""
    readme = root / "README.md"
    if not readme.is_file():
        return []
    found: list[str] = []
    for info, line in fence_lines(_safe_read_text(root, readme)):
        if info not in SHELL_FENCES:
            continue
        line = re.sub(r"^\s*[$>]\s*", "", line)
        line = re.sub(r"\s+#.*$", "", line).strip()
        words = line.split()
        allowed = SUBCOMMANDS.get(words[0]) if words else None
        if allowed and not re.fullmatch(allowed, words[1] if len(words) > 1 else ""):
            continue
        if words and words[0] == "just" and not (root / "justfile").is_file():
            continue  # without a justfile `just …` is prose
        if RUN_TOOLS.fullmatch(line) and RUN_WORDS.search(line) and line not in found:
            found.append(line)
    return found[: 2 * MAX_RUN_COMMANDS]


def _cell(command: str) -> str:
    return command.replace("`", "").replace("|", "\\|")


def _run_rows(root: Path, readme: bool = True) -> list[tuple[str, str, str]]:
    """Install, run and test commands of one folder, from its manifests and Makefile (and, for
    the project root, the README)."""
    rows: list[tuple[str, str, str]] = []

    def has(name: str) -> bool:
        return (root / name).is_file()

    def read(name: str) -> str:
        return _safe_read_text(root, root / name) if has(name) else ""

    data: dict[str, object] = {}
    if has("pyproject.toml"):
        try:
            import tomllib

            data = tomllib.loads(read("pyproject.toml"))
        except (ImportError, ValueError):
            data = {}
    uv = has("uv.lock")
    prefix = "uv run " if uv else ""
    if uv:
        rows.append(("Kur", "uv sync", "uv.lock"))
    elif has("poetry.lock"):
        rows.append(("Kur", "poetry install", "poetry.lock"))
    elif has("requirements.txt"):
        rows.append(("Kur", "pip install -r requirements.txt", "requirements.txt"))
    elif has("pyproject.toml"):
        rows.append(("Kur", "pip install -e .", "pyproject.toml"))
    for name, _ in entry_aliases(root):
        rows.append(("Çalıştır", f"{prefix}{name.split('`')[1]}", "pyproject: scripts"))
        break
    tool = data.get("tool", {})
    pytest_config = isinstance(tool, dict) and "pytest" in tool
    if (
        pytest_config
        or has("pytest.ini")
        or (has("pyproject.toml") and "pytest" in read("pyproject.toml"))
    ):
        rows.append(("Test", f"{prefix}pytest", "pyproject: pytest" if pytest_config else "pytest"))
    if has("package.json"):
        manager = "pnpm" if has("pnpm-lock.yaml") else "yarn" if has("yarn.lock") else "npm"
        rows.append(("Kur", f"{manager} install", "package.json"))
        scripts = re.search(r'"scripts"\s*:\s*\{(.*?)\}', read("package.json"), re.DOTALL)
        names = re.findall(r'"([\w:.-]+)"\s*:', scripts.group(1)) if scripts else []
        for name in names[:MAX_RUN_COMMANDS]:
            purpose = "Test" if name.startswith("test") else "Betik"
            rows.append((purpose, f"{manager} run {name}", "package.json: scripts"))
    if has("Makefile"):
        targets = re.findall(r"^([A-Za-z][\w-]*)\s*:(?!=)", read("Makefile"), re.MULTILINE)
        for name in list(dict.fromkeys(targets))[:MAX_RUN_COMMANDS]:
            rows.append(
                ("Test" if name.startswith("test") else "Hedef", f"make {name}", "Makefile")
            )
    if has("pom.xml"):
        rows += [("Derle", "mvn package", "pom.xml"), ("Test", "mvn test", "pom.xml")]
    if has("go.mod"):
        rows += [("Çalıştır", "go run .", "go.mod"), ("Test", "go test ./...", "go.mod")]
    if has("Cargo.toml"):
        rows += [("Çalıştır", "cargo run", "Cargo.toml"), ("Test", "cargo test", "Cargo.toml")]

    def bare(cmd: str) -> str:
        return re.sub(r"^(?:uv run|poetry run)\s+", "", cmd)

    have = {bare(cmd) for _, cmd, _ in rows}
    if readme:
        rows += [
            ("README", cmd, "README.md") for cmd in readme_commands(root) if bare(cmd) not in have
        ]
    return rows


SUB_MANIFESTS = ("pyproject.toml", "requirements.txt", "package.json", "Makefile", "pom.xml")


def sub_projects(root: Path, depth: int = 3) -> list[Path]:
    """Folders below the root (skipped ones left out) that hold a project manifest."""
    found: list[Path] = []
    level = [root]
    for _ in range(depth):
        nxt: list[Path] = []
        for folder in level:
            try:
                children = sorted(p for p in folder.iterdir() if p.is_dir() and not _is_link(p))
            except OSError:
                continue
            for child in children:
                if child.name in SKIP_DIRS or child.name.startswith("."):
                    continue
                nxt.append(child)
                if any((child / m).is_file() for m in SUB_MANIFESTS):
                    found.append(child)
        level = nxt
    return found[:6]


def run_block(facts: Facts) -> str:
    """How to install, run and test, read from manifests, Makefile targets and the README; a
    monorepo's sub-projects each get their own rows, run from their folder."""
    root = facts.root
    rows = _run_rows(root)
    for folder in sub_projects(root):
        rel = folder.relative_to(root).as_posix()
        for purpose, cmd, src in _run_rows(folder, readme=False):
            rows.append((purpose, f"cd {rel} && {cmd}", f"{rel}/{src}"))
    if not rows:
        return "_Çalıştırma/test komutu algılanamadı: README'ye bak ya da `Açık soru:` yaz._"
    lines = ["| Amaç | Komut | Kaynak |", "|---|---|---|"]
    lines += [
        f"| {purpose} | `{_cell(cmd)}` | {markdown_safe(src)} |" for purpose, cmd, src in rows
    ]
    return "\n".join(lines)


# ------------------------------------------------------------------------------ borç ve kararlar

MAX_BIGGEST = 5
MAX_UNTESTED = 10
DEP_FILES = ("pyproject.toml", "package.json", "requirements*.txt", "pom.xml", "go.mod")
DECISION_DIRS = {"adr", "adrs", "decisions"}
MAX_DECISION_FILES = 30
MAX_DEP_COMMITS = 8
MAX_DEP_CHANGES = 6


def test_files(root: Path) -> list[Path]:
    """Python test files: under a test directory or named `test_*.py` / `*_test.py`."""
    found: list[Path] = []
    for path in _python_files(root):
        parts = path.relative_to(root).parts
        if _safe_path(root, path) is None:
            continue
        if any(p in TEST_DIRS for p in parts[:-1]) or re.fullmatch(r"test_.*|.*_test", path.stem):
            found.append(path)
    return found


def tested_modules(facts: Facts) -> set[str] | None:
    """Modules some test file imports (`import a.b`, `from a import b`); None: no tests."""
    files = test_files(facts.root)
    if not files:
        return None
    known = set(facts.modules)
    seen: set[str] = set()
    for path in files:
        try:
            tree = ast.parse(_safe_read_text(facts.root, path))
        except (SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            for name in names:
                if name in known:
                    seen.add(name)
    return seen


def untested_modules(facts: Facts) -> list[ModuleInfo] | None:
    """Modules no test file imports, biggest first (heuristic); None when there are no tests."""
    seen = tested_modules(facts)
    if seen is None:
        return None
    rest = [
        m
        for m in facts.modules.values()
        if m.name not in seen and not m.path.endswith("__init__.py") and (m.functions or m.classes)
    ]
    return sorted(rest, key=lambda m: (-m.lines, m.name))


def debt_block(facts: Facts) -> str:
    todos = todo_counts(facts)
    out = [
        "TODO/FIXME/HACK sayısı: "
        + (", ".join(f"`{c}` {n}" for c, n in sorted(todos.items())) or "yok")
    ]
    _, _, pkg_edges = package_graph(facts)
    cycles = [("Paket", g, pkg_edges) for g in import_cycles(pkg_edges)] + [
        ("Bileşen", g, facts.component_edges())
        for g in import_cycles(facts.component_edges())
        if len(g) > 1
    ]
    out += ["", "**Import döngüleri** (paketler/bileşenler arası):", ""]
    seen: set[str] = set()
    for kind, group, edges in cycles:
        line = f"- {kind}: {cycle_description(group, edges)}"
        if line not in seen:
            seen.add(line)
            out.append(line)
    if not seen:
        out.append("- yok")
    modules = sorted(facts.modules.values(), key=lambda m: (-m.lines, m.name))
    out += ["", "**En büyük modüller (satır):**", "", "| Modül | Satır |", "|---|---|"]
    out += [f"| `{m.name}` | {m.lines} |" for m in modules[:MAX_BIGGEST]]
    comps = facts.components()
    sizes = {c: sum(m.lines for m in mods) for c, mods in comps.items()}
    total = sum(sizes.values()) or 1
    out += [
        "",
        "**Kod payı (bileşen başına satır):**",
        "",
        "| Bileşen | Satır | Pay |",
        "|---|---|---|",
    ]
    for comp, lines in sorted(sizes.items(), key=lambda item: (-item[1], item[0])):
        out.append(f"| `{comp}` | {lines} | %{round(100 * lines / total)} |")
    out += ["", "**Testi olmayan modüller** (sezgisel: hiçbir test dosyası import etmiyor):", ""]
    rest = untested_modules(facts)
    if rest is None:
        out.append("- Test dosyası bulunamadı.")
    elif not rest:
        out.append("- yok")
    else:
        out.append(f"- Toplam {len(rest)}; en büyükleri:")
        out += [f"  - `{m.name}` ({m.lines} satır)" for m in rest[:MAX_UNTESTED]]
    return "\n".join(out)


def _title(root: Path, path: Path) -> str:
    for line in _safe_read_text(root, path).splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return ""


def decision_files(root: Path) -> list[Path]:
    """ADR-style files: adr/decisions folders, `*.adr.md`, `ADR-*.md`, `.memory/decisions`."""
    found: list[Path] = []
    for folder, dirs, files in _walk(root):
        dirs[:] = sorted(
            d for d in dirs if d not in SKIP_DIRS and (not d.startswith(".") or d == ".memory")
        )
        rel = folder.relative_to(root)
        for name in sorted(files):
            if not name.lower().endswith(".md"):
                continue
            in_dir = any(p.lower() in DECISION_DIRS for p in rel.parts)
            adr_name = name.lower().endswith(".adr.md") or re.match(r"adr-.*\.md$", name, re.I)
            if (in_dir or adr_name) and name.lower() != "readme.md":
                found.append(folder / name)
    return sorted(found, key=lambda p: p.relative_to(root).as_posix())[:MAX_DECISION_FILES]


def _requirement(text: str) -> tuple[str, str] | None:
    found = re.match(r"\s*([A-Za-z][\w.\-]*)\s*(?:\[[^\]]*\])?\s*([^;#]*)", text)
    return (found.group(1).lower(), found.group(2).strip()) if found else None


def manifest_dependencies(name: str, text: str) -> dict[str, str]:
    """Declared dependencies (name → version spec) of one manifest; only dependency tables."""
    found: dict[str, str] = {}

    def add_list(items: object) -> None:
        for item in items if isinstance(items, list) else []:
            if isinstance(item, str) and (req := _requirement(item)):
                found[req[0]] = req[1]

    def add_map(items: object) -> None:
        for key, value in items.items() if isinstance(items, dict) else []:
            if key != "python":
                found[str(key)] = str(
                    value.get("version", "") if isinstance(value, dict) else value
                )

    base = name.rsplit("/", 1)[-1]
    if base == "pyproject.toml":
        try:
            import tomllib

            data = tomllib.loads(text)
        except (ImportError, ValueError):
            return {}
        project = data.get("project", {})
        add_list(project.get("dependencies"))
        for group in (project.get("optional-dependencies") or {}).values():
            add_list(group)
        for group in (data.get("dependency-groups") or {}).values():
            add_list(group)
        add_list(data.get("build-system", {}).get("requires"))
        poetry = data.get("tool", {}).get("poetry", {})
        add_map(poetry.get("dependencies"))
        add_map(poetry.get("dev-dependencies"))
        for group in (poetry.get("group") or {}).values():
            add_map(group.get("dependencies") if isinstance(group, dict) else None)
    elif base == "package.json":
        try:
            data = json.loads(text)
        except ValueError:
            return {}
        for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
            add_map(data.get(key) if isinstance(data, dict) else None)
    elif base.endswith(".txt"):
        add_list([ln for ln in text.splitlines() if not ln.lstrip().startswith(("-", "#"))])
    elif base == "pom.xml":
        for block in re.findall(r"<dependency>(.*?)</dependency>", text, re.DOTALL):
            artifact = re.search(r"<artifactId>\s*([^<\s]+)", block)
            version = re.search(r"<version>\s*([^<\s]+)", block)
            if artifact:
                found[artifact.group(1)] = version.group(1) if version else ""
    elif base == "go.mod":
        for line in text.splitlines():
            req = re.match(r"\s*(?:require\s+)?([\w.\-]+/[\w./\-]+)\s+(v\S+)", line)
            if req:
                found[req.group(1)] = req.group(2)
    return found


def dependency_changes(root: Path, sha: str, files: list[str]) -> list[str]:
    """`+name`, `-name`, `~name` between the manifests at `sha^` and `sha`."""
    before: dict[str, str] = {}
    after: dict[str, str] = {}
    for path in files:
        before |= manifest_dependencies(path, git(root, "show", f"{sha}^:{path}"))
        after |= manifest_dependencies(path, git(root, "show", f"{sha}:{path}"))
    changes = [f"+{n}" for n in sorted(after) if n not in before]
    changes += [f"-{n}" for n in sorted(before) if n not in after]
    changes += [f"~{n}" for n in sorted(after) if n in before and after[n] != before[n]]
    return changes


def dependency_commits(root: Path) -> list[str]:
    specs = [f":(glob)**/{n}" for n in DEP_FILES]
    log = git(
        root, "log", "--no-merges", "-n", str(4 * MAX_DEP_COMMITS),
        "--format=%h %ad %s", "--date=short", "--", *specs,
    )  # fmt: skip
    rows: list[str] = []
    for line in log.splitlines():
        sha = line.split(" ", 1)[0]
        names = git(root, "show", "--name-only", "--format=", sha, "--", *specs).splitlines()
        changes = dependency_changes(root, sha, [n for n in names if n])
        if not changes:  # classifiers, scripts, packages … are not dependency decisions
            continue
        shown = ", ".join(f"`{c}`" for c in changes[:MAX_DEP_CHANGES])
        more = f", +{len(changes) - MAX_DEP_CHANGES}" if len(changes) > MAX_DEP_CHANGES else ""
        rows.append(f"- {markdown_safe(line)} — {shown}{more}")
        if len(rows) == MAX_DEP_COMMITS:
            break
    return rows


def decisions_block(facts: Facts) -> str:
    root = facts.root
    files = decision_files(root)
    out = ["**Karar kayıtları (dosya):**", ""]
    for path in files:
        title = _title(root, path)
        rel = path.relative_to(root).as_posix()
        out.append(f"- `{rel}`" + (f" — {_short(title)}" if title else ""))
    if not files:
        out.append("- yok")
    out += ["", "**Bağımlılık dosyasını değiştiren commit'ler** (teknoloji seçimi ipucu):", ""]
    commits = dependency_commits(root)
    out += commits or ["- yok" if git(root, "rev-parse", "HEAD") else "- git yok"]
    if not files:
        out += [
            "",
            "Açık soru: kararların nedeni (karar kaydı yok; commit'ler yalnız ne olduğunu söyler).",
        ]
    return "\n".join(out)


def runtime_constraints(root: Path) -> list[str]:
    """Language/runtime constraints from the manifests, each with its source file."""
    found: list[str] = []

    def read(name: str) -> str:
        path = root / name
        return _safe_read_text(root, path) if path.is_file() else ""

    if pyproject := read("pyproject.toml"):
        try:
            import tomllib

            data = tomllib.loads(pyproject)
        except (ImportError, ValueError):
            data = {}
        if version := data.get("project", {}).get("requires-python"):
            found.append(f"Python `{version}` (pyproject: requires-python)")
    if version := read(".python-version").strip():
        found.append(f"Python `{version}` (.python-version)")
    if package := read("package.json"):
        found.append("Node.js paketi (package.json)")
        node = re.search(r'"engines"\s*:\s*\{[^}]*"node"\s*:\s*"([^"]+)"', package)
        if node:
            found[-1] = f"Node.js `{node.group(1)}` (package.json: engines)"
    if version := read(".nvmrc").strip():
        found.append(f"Node.js `{version}` (.nvmrc)")
    if mod := re.search(r"^go\s+(\S+)", read("go.mod"), re.MULTILINE):
        found.append(f"Go `{mod.group(1)}` (go.mod)")
    if pom := re.search(
        r"<(?:java\.version|maven\.compiler\.(?:release|source))>([^<]+)<", read("pom.xml")
    ):
        found.append(f"Java `{pom.group(1)}` (pom.xml)")
    return found


# ------------------------------------------------------------------------------ bloklar


STAMP = re.compile(r"Koddan üretildi: commit `(\w+)`, (\d{4}-\d{2}-\d{2})")


def head_commit(root: Path) -> str:
    return git(root, "rev-parse", "--short", "HEAD")


def blocks(facts: Facts) -> dict[str, str]:
    root = facts.root
    commit = head_commit(root) or "git yok"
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
    return {
        "header": (
            f"> Koddan üretildi: commit `{commit}`, {date.today().isoformat()}. "
            "`gen` blokları her `archdoc.py write` ile yenilenir; elle düzenleme bloğun dışına."
        ),
        "constraints": (
            "Dil ve çalışma zamanı: "
            + ("; ".join(runtime_constraints(root)) or "—")
            + "\n\nBağımlılıklar (pyproject): "
            + (", ".join(f"`{d}`" for d in deps) or "—")
        ),
        "external-packages": (
            "Kodun import ettiği dış paketler (dış sistemlere köprü adayları): "
            + (", ".join(f"`{n}` ({c})" for n, c in third) or "—")
        ),
        "components": component_diagram(facts) + "\n\n" + component_table,
        "classes": class_diagrams(facts),
        "packages": package_diagram(facts),
        "tour": tour_block(facts),
        "glossary": glossary_block(facts),
        "run": run_block(facts),
        "deployment": "\n".join(deploy_lines)
        or "_Giriş noktası ya da dağıtım dosyası bulunamadı._",
        "git-decisions": decisions_block(facts),
        "debt": debt_block(facts),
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
NODE_TEXT = re.compile(r"([A-Za-z_]\w*)\s*(?:\[\"([^\"]*)\"\]|\[([^\]\"]*)\]|\{\"?([^}\"]*)\"?\})")
SEQ_ARROW = re.compile(
    r"^\s*([\w.]+)\s*(<<-->>|<<->>|--?>>|--?>|--?[)x])[+-]?\s*([\w.]+)\s*:\s*(.*)$"
)
IDENT_CALL = re.compile(r"(?<!\w)([^\W\d]\w*)\(")
SEQUENCE = re.compile(r"^\s*sequenceDiagram\b", re.MULTILINE)
ACTIVITY_MARK = re.compile(r"^\s*%%\s*(?:activity|etkinlik)\b", re.MULTILINE | re.IGNORECASE)
CODE_CALL = re.compile(r"(?<![\w.])([^\W\d][\w.]*)\(\)")
PARTICIPANT = re.compile(r"^\s*(participant|actor)\s+([\w.]+)(?:\s+as\s+(.+))?$")


def _top_calls(label: str) -> list[str]:
    """Names called at the top level of a label: `a(b(x)); c()` → a, c (b is an argument)."""
    found: list[str] = []
    for match in IDENT_CALL.finditer(label):
        before = label[: match.start()]
        if before.count("(") - before.count(")") <= 0:
            found.append(match.group(1))
    return found


def _methods_of(cls: ClassInfo, facts: Facts, seen: set[str]) -> set[str] | None:
    """Methods incl. inherited; None when a base is outside the project (or ambiguous)."""
    seen.add(cls.qname)
    found = set(cls.all_methods) | set(cls.attributes)
    for base in cls.bases:
        if re.sub(r"\[.*", "", base).split(".")[-1] in NEUTRAL_BASES:
            continue
        parent = facts.resolve_ref(base, cls.module, exclude=cls)
        if parent is None:
            return None
        if parent.qname in seen:
            continue
        inherited = _methods_of(parent, facts, seen)
        if inherited is None:
            return None
        found |= inherited
    return found


def _ancestor_modules(cls: ClassInfo, facts: Facts) -> set[str]:
    modules, todo, seen = {cls.module}, [cls], {cls.qname}
    while todo:
        current = todo.pop()
        for base in current.bases:
            parent = facts.resolve_ref(base, current.module, exclude=current)
            if parent and parent.qname not in seen:
                seen.add(parent.qname)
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


def check_activity(body: str, facts: Facts) -> tuple[list[str], set[str]]:
    """`name()` / `Class.method()` / `module.func()` in labels must exist; unknown prefixes
    that look external (lowercase: `asyncio.`) are only noted."""
    known = _code_names(facts)
    builtin = set(dir(builtins))
    imported = {n for m in facts.modules.values() for n in m.imported_names}
    problems: list[str] = []
    external: set[str] = set()
    for token in sorted(set(CODE_CALL.findall(body))):
        parts = token.split(".")
        name = parts[-1]
        if len(parts) == 1:
            if name not in known | builtin | imported:
                problems.append(f"etkinlik: `{token}()` kodda yok")
            continue
        head = parts[-2]
        if parts[0] in ("self", "cls"):
            continue
        classes = facts.by_name.get(head)
        modules = [
            m
            for m in facts.modules.values()
            if m.name == ".".join(parts[:-1]) or m.name.split(".")[-1] == head
        ]
        if classes:
            sets = [_methods_of(c, facts, set()) for c in classes]
            ok = any(found is None or name in found for found in sets)
        elif modules:
            ok = any(
                name in {*m.functions, *m.imported_names, *(c.name for c in m.classes)}
                for m in modules
            )
        elif head[:1].isupper() and head not in builtin | imported:
            ok = False  # CamelCase but no such class (typo): report
        else:
            external.add(f"{token}()")  # library call: cannot be checked
            continue
        if not ok:
            problems.append(f"etkinlik: `{token}()` kodda yok")
    return problems, external


def check_sequence(
    body: str,
    facts: Facts,
    resolve: Callable[[str], str | None],
    labels: dict[str, str],
    actors: set[str],
) -> tuple[list[str], list[str]]:
    """Arrow `A->>B: m()`: A's module must import B's (a reverse import only passes dashed
    return arrows); every top-level `m()` in the label must exist on B."""
    lower = {c.lower(): c for c in facts.by_name}
    module_tails = {m.split(".")[-1].lower() for m in facts.modules}

    def target(node: str, caller: str | None) -> tuple[str | None, ClassInfo | None]:
        if node in actors:
            return None, None
        keys = [t.strip().strip('"').split("<br")[0].strip() for t in (labels.get(node, ""), node)]
        for key in keys:
            if key in facts.by_name:
                picked = facts.pick(facts.by_name[key], caller)
                return (picked.module, picked) if picked else (None, None)
        found = resolve(node)
        if found is None:
            return None, None
        for key in keys:
            if key.lower() in lower and key.lower() not in module_tails:
                picked = facts.pick(facts.by_name[lower[key.lower()]], caller)
                return (picked.module, picked) if picked else (None, None)
        return found, None

    problems: list[str] = []
    notes: list[str] = []
    for line in body.splitlines():
        match = SEQ_ARROW.match(line)
        if not match:
            continue
        a, arrow, b, label = match.groups()
        mod_a, _ = target(a, None)
        mod_b, cls_b = target(b, mod_a)
        text = line.strip()
        returns = arrow.startswith("--") or arrow.startswith("<<")
        if mod_a and mod_b and mod_a != mod_b:
            if mod_a in facts.modules and mod_b in facts.modules:
                related: set[str] = {mod_b} | (_ancestor_modules(cls_b, facts) if cls_b else set())
                reverse = mod_a in facts.modules[mod_b].imports
                if not facts.modules[mod_a].imports & related:
                    if not reverse:
                        problems.append(f"`{text}`: `{mod_a}` ile `{mod_b}` arasında import yok")
                        continue
                    if not returns:
                        notes.append(
                            f"`{text}`: yalnız ters yönde import var (`{mod_b}` → `{mod_a}`); "
                            "geri çağrıysa kaynağını belirt"
                        )
            elif not _depends(facts, mod_a, mod_b) and not _depends(facts, mod_b, mod_a):
                problems.append(f"`{text}`: `{mod_a}` ile `{mod_b}` arasında import yok")
                continue
        if arrow.startswith("--") or mod_b not in facts.modules:
            continue  # dashed arrows are returns; unresolved callee is covered by `not:` notes
        classes = facts.classes()
        if cls_b is not None:
            methods = _methods_of(cls_b, facts, set())
            allowed = None if methods is None else {*methods, cls_b.name}
            owner = f"`{cls_b.name}` sınıfında"
        else:
            info = facts.modules[mod_b]
            allowed = {*info.functions, *info.imported_names}
            for cls in info.classes:
                allowed |= {cls.name, *cls.all_methods}
            for origin in info.imported_origins:  # classes the package re-exports
                if origin in classes:
                    allowed |= {classes[origin].name, *classes[origin].all_methods}
            owner = f"`{mod_b}` modülünde"
        for method in _top_calls(label):
            if allowed is not None and method not in allowed:
                problems.append(f"`{text}`: {owner} `{method}()` yok")
    return problems, notes


def _depends_via_importer(facts: Facts, a: str, b: str) -> bool:
    """Activity steps a → b: some module imports both (it drives them), so the flow is real."""
    return any(a in m.imports and b in m.imports for m in facts.modules.values())


def check_diagram(body: str, facts: Facts) -> tuple[list[str], set[str], list[str]]:
    """Modelin çizdiği diyagram: (kodda karşılığı olmayan oklar, koddan olmayan adlar, notlar)."""
    is_sequence = bool(SEQUENCE.search(body))
    is_activity = bool(ACTIVITY_MARK.search(body)) and not is_sequence
    index = _names(facts)
    labels: dict[str, str] = {}
    actors: set[str] = set()
    if is_activity:
        for node, *texts in NODE_TEXT.findall(body):
            labels.setdefault(node, next((t for t in texts if t), "").strip())
    elif not is_sequence:
        for node, label in LABEL.findall(body):
            labels.setdefault(node, label.strip())
    for line in body.splitlines():
        match = PARTICIPANT.match(line)
        if match:
            kind, node, alias = match.groups()
            labels[node] = (alias or node).strip()
            if kind == "actor":
                actors.add(node)

    def resolve(node: str) -> str | None:
        if node in actors:
            return None
        for candidate in (labels.get(node, ""), node):
            key = candidate.strip().strip('"').split("<br")[0].strip().lower()
            if key in index:
                return index[key]
            if key.replace("_", ".") in index:
                return index[key.replace("_", ".")]
        if is_activity:  # a node naming code: `Class.method()` → the class
            for token in CODE_CALL.findall(labels.get(node, "")):
                key = token.split(".")[-2 if "." in token else -1].lower()
                if key in index:
                    return index[key]
        return None

    problems: list[str] = []
    notes: list[str] = []
    foreign: set[str] = set()
    if is_activity:
        found, external = check_activity(body, facts)
        problems += found
        if external:
            notes.append(
                "etkinlik: kütüphane çağrıları denetlenmedi: " + ", ".join(sorted(external))
            )
    for line in body.splitlines() if not is_sequence else []:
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
            if resolved is None and not is_activity:
                foreign.add(labels.get(node, node))
        if not (ra and rb and ra != rb) or facts.component(ra) == facts.component(rb):
            continue
        if _depends(facts, ra, rb) or _depends(facts, rb, ra):
            continue
        if not (is_activity and _depends_via_importer(facts, ra, rb)):
            problems.append(f"`{line.strip()}`: `{ra}` ile `{rb}` arasında import yok")
    if is_sequence:
        found, extra = check_sequence(body, facts, resolve, labels, actors)
        problems += found
        notes += extra
        for line in body.splitlines():  # unresolved participants stay visible as `not:` names
            match = SEQ_ARROW.match(line)
            for node in (match.group(1), match.group(3)) if match else ():
                if resolve(node) is None:
                    foreign.add(labels.get(node, node))
    return problems, foreign, notes


def table_rows(content: str) -> list[tuple[list[str], list[list[str]]]]:
    """Markdown tables in `content`: (header cells, data rows); the separator row is dropped."""
    tables: list[tuple[list[str], list[list[str]]]] = []
    current: list[list[str]] = []
    for line in [*content.splitlines(), ""]:
        if line.strip().startswith("|"):
            cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]]
            current.append(cells)
            continue
        if current:
            body = [r for r in current if not all(re.fullmatch(r":?-{3,}:?", c) for c in r if c)]
            if len(body) >= 1:
                tables.append((body[0], body[1:]))
            current = []
    return tables


def _column(header: list[str], name: str) -> int | None:
    for i, cell in enumerate(header):
        if cell.lower() == name.lower():
            return i
    return None


def check_decisions(content: str) -> list[str]:
    """Section 9 (Nygard ADR table): one row with a Bağlam and a Karar (an open question is
    a valid value), or an open question in the section."""
    for header, rows in table_rows(content):
        context, decision = _column(header, "Bağlam"), _column(header, "Karar")
        if context is None or decision is None:
            continue
        for row in rows:
            if max(context, decision) < len(row) and row[context] and row[decision]:
                return []  # `Açık soru: …` counts as a filled Karar
        return ["9. bölüm: ADR satırı yok (Bağlam ve Karar dolu bir satır ya da `Açık soru:`)"]
    if OPEN_QUESTION in content:
        return []
    return [
        "9. bölüm: ADR tablosu yok (`Bağlam | Karar | Durum | Sonuçlar | Elenen alternatifler`)"
    ]


def check_quality(content: str) -> list[str]:
    """Section 10 scenario rows need a Ölçü value or an open question."""
    found = False
    errors: list[str] = []
    for header, rows in table_rows(content):
        measure = _column(header, "Ölçü")
        if measure is None:
            continue
        found = True
        for n, row in enumerate(rows, 1):
            value = row[measure] if measure < len(row) else ""
            if not value and OPEN_QUESTION not in " ".join(row):
                errors.append(f"10. bölüm: {n}. senaryoda Ölçü yok (değer ya da `Açık soru:`)")
    if not found and OPEN_QUESTION not in content:
        errors.append("10. bölüm: senaryo tablosu yok (`... | Ölçü`)")
    return errors


def verify(doc: Path, facts: Facts) -> int:
    if not doc.is_file():
        print(f"HATA: {doc} yok; önce `archdoc.py write {doc}`")
        return 1
    text = doc.read_text(encoding="utf-8")
    errors: list[str] = []
    notes: list[str] = []
    head = head_commit(facts.root)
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
    new_format = any(m.group(1) is None for m in starts)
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
        if new_format and match.group(1) == "9":
            errors += check_decisions(content)
        if new_format and match.group(1) == "10" and content:
            errors += check_quality(content)
        if (
            match.group(1) == "0"
            and "sequenceDiagram" not in content
            and OPEN_QUESTION not in content
        ):
            errors.append(
                f"{title}: ana akış `sequenceDiagram`ı yok (çiz ya da `{OPEN_QUESTION}: …` yaz)"
            )
    if PLACEHOLDER_MARK in HINT.sub("", outside):
        errors.append(f"yer tutucu: `{PLACEHOLDER_MARK}` yazan yer doldurulmamış")
    for diagram in re.findall(r"```mermaid\n(.*?)```", outside, re.DOTALL):
        problems, foreign, extra = check_diagram(diagram, facts)
        errors += [f"diyagram: {p}" for p in problems]
        notes += extra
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
    out += [
        f"- {m.name} ({count}){': ' + m.doc if m.doc else ''}"
        for m, count in facts.reading_order()[:TOUR_MODULES]
    ]
    out.append("\n## Sözlük adayları (en çok başvurulan sınıflar)")
    refs = facts.class_refs()
    public = [c for c in facts.classes().values() if not c.name.startswith("_")]
    cands = sorted(public, key=lambda c: (-refs[c.qname], c.qname))
    out += [
        f"- {c.name} ({refs[c.qname]}){': ' + c.doc if c.doc else ''}"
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


REPORT_TEMPLATE = Path(__file__).resolve().parent.parent / "references" / "report-template.html"
_PLACEHOLDER = re.compile(r"\{\{(MARKDOWN|PROJECT|COMMIT|DATE)\}\}")


def encode_markdown(markdown: str) -> str:
    """Keep `</script` and `<!--` out of the script element; the page reverses it."""
    return re.sub(r"<(?=[/!\\])", lambda m: "<\\", markdown)


def fill_report(template: str, markdown: str, project: str, commit: str, day: str) -> str:
    values = {
        "MARKDOWN": encode_markdown(markdown),
        "PROJECT": html.escape(project, quote=True),
        "COMMIT": html.escape(commit, quote=True),
        "DATE": html.escape(day, quote=True),
    }
    # One pass: placeholder-looking text inside the Markdown is never expanded.
    return _PLACEHOLDER.sub(lambda m: values[m.group(1)], template)


def project_name(root: Path) -> str:
    text = _safe_read_text(root, root / "pyproject.toml")
    if text:
        try:
            import tomllib

            data = tomllib.loads(text)
        except (ImportError, ValueError):
            data = {}
        for name in (
            data.get("project", {}).get("name"),
            data.get("tool", {}).get("poetry", {}).get("name"),
        ):
            if isinstance(name, str) and name:
                return name
    return root.resolve().name


def find_browser() -> str | None:
    """A Chromium-family browser for headless printing, or None."""
    names = (
        "msedge",
        "chrome",
        "chromium",
        "chromium-browser",
        "google-chrome",
        "google-chrome-stable",
        "microsoft-edge",
        "microsoft-edge-stable",
    )
    for name in names:
        if found := shutil.which(name):
            return found
    for mac in (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
    ):
        if Path(mac).is_file():
            return mac
    roots = [os.environ.get(k) for k in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")]
    for base in filter(None, roots):
        for rel in (
            "Microsoft/Edge/Application/msedge.exe",
            "Google/Chrome/Application/chrome.exe",
        ):
            if (Path(base) / rel).is_file():
                return str(Path(base) / rel)
    return None


def print_pdf(page: Path, pdf: Path) -> bool:
    browser = find_browser()
    if browser is None:
        print("PDF üretilemedi: Chromium/Edge/Chrome bulunamadı; HTML hazır, tarayıcıdan yazdırın.")
        return False
    pdf.unlink(missing_ok=True)  # an old PDF must not pass for this run's output
    profile = tempfile.mkdtemp(prefix="archdoc-browser-")
    command = [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--no-pdf-header-footer",
        f"--user-data-dir={profile}",
        f"--print-to-pdf={pdf.resolve()}",
        "--virtual-time-budget=20000",
        page.resolve().as_uri(),
    ]
    try:  # no captured pipes: a timed-out browser's children would keep them open on Windows
        subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    if pdf.is_file():
        print(pdf)
        return True
    print("PDF üretilemedi: tarayıcı çıktı vermedi; HTML hazır.")
    return False


def render(argv: list[str]) -> int:
    options = argparse.ArgumentParser(prog="archdoc.py render")
    options.add_argument("doc", type=Path)
    options.add_argument("out", type=Path, nargs="?")
    options.add_argument("--project")
    options.add_argument("--pdf", action="store_true")
    args = options.parse_args(argv)
    if not args.doc.is_file():
        print(f"doküman yok: {args.doc}")
        return 2
    root = Path.cwd()
    out = args.out or args.doc.with_suffix(".html")
    markdown = args.doc.read_text(encoding="utf-8")
    stamp = STAMP.search(markdown)  # the doc's own header is the source of truth
    commit, day = stamp.groups() if stamp else (head_commit(root) or "-", date.today().isoformat())
    page = fill_report(
        REPORT_TEMPLATE.read_text(encoding="utf-8"),
        markdown,
        args.project or project_name(root),
        commit,
        day,
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8", newline="\n")
    print(out)
    if args.pdf:
        print_pdf(out, out.with_suffix(".pdf"))
    return 0


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to a legacy codepage
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
    if not argv or argv[0] not in {"facts", "write", "check", "render"}:
        print(__doc__)
        return 2
    command, rest = argv[0], argv[1:]
    if command == "render":
        return render(rest)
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


# ------------------------------------------------------------------------------ proje türü
# `archdoc.py type [proje]` prints {"type", "secondary", "signals"} as JSON (design_guide S0).

TYPE_MANIFESTS = (
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "package.json",
    "Cargo.toml",
    "pom.xml",
    "go.mod",
    "Gemfile",
)
TYPE_DEP_FILES = ("requirements*.txt", "pyproject.toml", "setup.py", "setup.cfg", "Pipfile")
TYPE_SIGNAL_ORDER = ("game", "device", "service", "frontend", "data", "cli")
TYPE_NAMES = {
    "game": "game-tooling",
    "device": "device-agent",
    "service": "web-service",
    "frontend": "web-frontend",
    "data": "data-ml",
    "cli": "cli-tool",
    "library": "library",
}
GAME_FILES = ("level.dat", "*.mca", "plugin.yml", "fabric.mod.json", "pack.mcmeta")
GAME_FILES += ("project.godot", "*.uproject")
GAME_DEPS = ("pygame", "panda3d", "bevy")
DEVICE_FILES = ("*.service", "*.rules", "platformio.ini", "*.ino", "sdkconfig")
DEVICE_DEPS = ("pyserial", "pyscard", "pykcs11", "pyusb", "bleak", "rpi.gpio", "smbus")
SERVICE_DEPS = ("fastapi", "flask", "django", "starlette", "aiohttp")
SERVICE_NODE = ("express", "fastify", "@nestjs/core")
FRONTEND_NODE = ("react", "vue", "svelte", "@angular/core", "next", "nuxt", "solid-js")
DATA_DEPS = ("pandas", "torch", "tensorflow", "scikit-learn", "pyspark", "airflow")
DATA_DEPS += ("prefect", "dagster", "dbt-core")


def _type_files(root: Path, depth: int = 3) -> list[Path]:
    """Project root and up to `depth` folders below (skipped and hidden folders left out): a
    monorepo keeps its manifests at `server/backend` and `client/frontend`."""
    found: list[Path] = []
    level = [root]
    for _ in range(depth + 1):
        nxt: list[Path] = []
        for folder in level:
            try:
                entries = sorted(folder.iterdir())[:400]
            except OSError:
                continue
            for entry in entries:
                if entry.name in SKIP_DIRS or entry.name.startswith("."):
                    continue
                found.append(entry)
                if entry.is_dir() and not _is_link(entry):
                    nxt.append(entry)
        level = nxt
    return found


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _word(name: str, text: str) -> bool:
    return re.search(r"(?<![\w.@/-])" + re.escape(name) + r"(?![\w-])", text) is not None


def detect_type(root: Path) -> dict[str, object]:
    import json

    entries = _type_files(root)
    names = {e.name for e in entries}
    rel = {e.relative_to(root).as_posix() for e in entries}

    def has_file(patterns: tuple[str, ...]) -> list[str]:
        return [e.name for e in entries if any(e.match(p) for p in patterns) and e.is_file()]

    deps = ""
    node: set[str] = set()
    for entry in entries:
        if entry.is_file() and any(entry.match(p) for p in TYPE_DEP_FILES):
            deps += "\n" + _safe_read_text(root, entry).lower()
        if entry.is_file() and entry.name == "package.json":
            try:
                data = json.loads(_safe_read_text(root, entry))
            except ValueError:
                data = {}
            if isinstance(data, dict):
                for key in ("dependencies", "devDependencies"):
                    section = data.get(key)
                    if isinstance(section, dict):
                        node |= {str(k) for k in section}
                if "bin" in data:
                    node.add("\0bin")
    build = "\n".join(
        _safe_read_text(root, e).lower()
        for e in entries
        if e.is_file() and (e.name in {"pom.xml", "go.mod"} or e.name.startswith("build.gradle"))
    )
    csproj = "\n".join(
        _safe_read_text(root, e) for e in entries if e.is_file() and e.suffix == ".csproj"
    )
    signals: dict[str, list[str]] = {name: [] for name in TYPE_SIGNAL_ORDER}
    signals["game"] += has_file(GAME_FILES)
    if "ProjectSettings" in names and "Assets" in names:
        signals["game"].append("ProjectSettings+Assets")
    signals["game"] += [d for d in GAME_DEPS if _word(d, deps)]
    signals["device"] += has_file(DEVICE_FILES)
    signals["device"] += [d for d in DEVICE_DEPS if _word(d, deps)]
    if "spring-boot" in build:
        signals["service"].append("spring-boot")
    signals["service"] += [d for d in SERVICE_DEPS if _word(d, deps)]
    signals["service"] += [d for d in SERVICE_NODE if d in node]
    if "Microsoft.AspNetCore" in csproj:
        signals["service"].append("Microsoft.AspNetCore")
    if "go.mod" in names and ("gin-gonic" in build or "labstack/echo" in build):
        signals["service"].append("go-http")
    signals["frontend"] += [d for d in FRONTEND_NODE if d in node]
    signals["data"] += [d for d in DATA_DEPS if _word(d, deps)]
    if "dvc.yaml" in names:
        signals["data"].append("dvc.yaml")
    if sum(1 for e in entries if e.suffix == ".ipynb") >= 3:
        signals["data"].append("notebooks")
    signals["data"] += [d for d in ("dags", "notebooks") if d in names and (root / d).is_dir()]
    if "[project.scripts]" in deps or "console_scripts" in deps or "\0bin" in node:
        signals["cli"].append("entry-scripts")
    if "src/main.rs" in rel or any(re.fullmatch(r"cmd/[^/]+/main\.go", r) for r in rel):
        signals["cli"].append("main-binary")
    present = [name for name in TYPE_SIGNAL_ORDER if signals[name]]
    manifest = any(name in names for name in TYPE_MANIFESTS) or bool(csproj) or bool(build)
    if "service" in present and "frontend" in present:
        main_type, rest = "full-stack", [s for s in present if s not in {"service", "frontend"}]
    elif present:
        main_type, rest = TYPE_NAMES[present[0]], present[1:]
    elif manifest:
        main_type, rest = "library", []
    else:
        main_type, rest = "unknown", []
    evidence = [f"{name}:{item}" for name in present for item in signals[name][:3]]
    return {"type": main_type, "secondary": rest, "signals": evidence}


def type_command(argv: list[str]) -> int:
    import json

    print(json.dumps(detect_type(Path(argv[0] if argv else ".")), ensure_ascii=False))
    return 0


def main_with_type(argv: list[str]) -> int:
    if argv and argv[0] == "type":
        for stream in (sys.stdout, sys.stderr):
            reconfigure = getattr(stream, "reconfigure", None)
            if reconfigure is not None:
                reconfigure(encoding="utf-8")
        return type_command(argv[1:])
    if argv and argv[0] == "structure":
        import structure  # sits next to this script

        return structure.main(argv[1:])
    return main(argv)


if __name__ == "__main__":
    # Windows looks for `git` or a browser in the current folder first: the documented project.
    os.environ["NODEFAULTCURRENTDIRECTORYINEXEPATH"] = "1"
    sys.exit(main_with_type(sys.argv[1:]))
