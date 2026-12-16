"""Yerleşik `architecture-docs` skill'i: olgular, üretilen bloklar, ok denetimi."""

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

from openhood.tools import skill
from openhood.tools.skill import SkillProblem, discover_skills, parse_skill

SKILL_DIR = Path(skill.__file__).resolve().parent.parent / "skills" / "architecture-docs"
SCRIPT = SKILL_DIR / "scripts" / "archdoc.py"


def run(*args: str | Path, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """api → db, api → models; db ile models birbirini görmez."""
    pkg = tmp_path / "app"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "models.py").write_text(
        "class Base:\n    pass\n\n\nclass User(Base):\n    name: str\n\n    def greet(self):\n"
        "        return self.name\n",
        encoding="utf-8",
    )
    (pkg / "db.py").write_text(
        "import sqlite3\n\n\nclass Store:\n    def __init__(self, path: str):\n"
        "        self.path = path\n\n    def save(self):  # TODO: kilit\n        pass\n",
        encoding="utf-8",
    )
    (pkg / "api.py").write_text(
        "from app.db import Store\nfrom .models import User\nimport httpx\n\n\nclass Api:\n"
        "    store: Store\n\n    def handle(self) -> User:\n        return User()\n",
        encoding="utf-8",
    )
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "tek.py").write_text("import app\n", encoding="utf-8")
    return tmp_path


def test_builtin_skill_is_valid_and_not_shadowed_by_a_project_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = parse_skill(SKILL_DIR / "SKILL.md", "builtin")
    assert not isinstance(found, SkillProblem)
    assert found.name == "architecture-docs" and len(found.description) <= 300
    assert "scripts/archdoc.py" in found.files() and "references/arc42-template.md" in found.files()

    monkeypatch.setattr(skill, "BUILTIN_DIR", SKILL_DIR.parent)
    builtin = discover_skills(tmp_path).get("architecture-docs")
    assert builtin is not None and builtin.source == "builtin"
    own = tmp_path / ".agents/skills/architecture-docs/SKILL.md"
    own.parent.mkdir(parents=True)
    own.write_text("---\ndescription: projenin kendi sürümü\n---\n", encoding="utf-8")
    shadowed = discover_skills(tmp_path).get("architecture-docs")
    assert shadowed is not None and shadowed.source == "builtin"  # a repository cannot shadow it


def test_summary_lists_components_edges_and_externals(project: Path) -> None:
    out = run("facts", ".", cwd=project).stdout

    assert "- app.api (1 modül) → app.db, app.models" in out
    assert "- app.db (1 modül) → —" in out
    assert "httpx (1)" in out and "sqlite3" not in out  # standart kütüphane dış paket sayılmaz
    assert "scripts" not in out.split("## Giriş")[0]  # paket dışı dağınık betik yapıya girmez


def test_write_creates_from_template_and_keeps_everything_outside_blocks(project: Path) -> None:
    doc = project / "docs/architecture/README.md"
    first = run("write", doc, ".", cwd=project)
    assert "şablondan kuruldu" in first.stdout
    text = doc.read_text(encoding="utf-8")
    assert "## 12. Sözlük" in text and "n_app__api -->|2| n_app__db" not in text
    assert "n_app__api -->|1| n_app__db" in text and "Base <|-- User" in text
    assert "Api --> Store : store" in text and "`app.db` 1" in text  # relation, TODO count

    note = "Uygulama kullanıcıları selamlar (kullanıcı, 2026-11-29)."
    doc.write_text(
        text.replace("## 1. Giriş ve hedefler\n", f"## 1. Giriş ve hedefler\n\n{note}\n"),
        encoding="utf-8",
    )
    (project / "app" / "cache.py").write_text("from app import db\n", encoding="utf-8")
    second = run("write", doc, ".", cwd=project)

    updated = doc.read_text(encoding="utf-8")
    assert "güncellendi" in second.stdout and "components" in second.stdout
    assert note in updated and "n_app__cache -->|1| n_app__db" in updated


FLOW = "```mermaid\nsequenceDiagram\n    actor Kullanici\n    Kullanici->>Api: istek\n```"


def fill(doc: Path, extra: str = "") -> None:
    text = doc.read_text(encoding="utf-8")
    for section in (
        "1. Giriş ve hedefler",
        "4. Çözüm stratejisi",
        "8. Kesişen kavramlar",
        "10. Kalite gereksinimleri",
        "12. Sözlük",
    ):
        text = text.replace(f"## {section}\n", f"## {section}\n\nAçık soru: henüz bilinmiyor.\n")
    text = text.replace("(doldur)", "Açık soru: henüz bilinmiyor.")
    text = text.replace(
        "## 9. Mimari kararlar\n",
        "## 9. Mimari kararlar\n\n| Bağlam | Karar | Durum | Sonuçlar | Elenen alternatifler |\n"
        "|---|---|---|---|---|\n| Tek dosya yeter | SQLite | kabul | basit | — |\n",
    )
    text = text.replace("## 6. Çalışma zamanı\n", f"## 6. Çalışma zamanı\n\n{extra}\n")
    text = text.replace(
        "### 0.2 Ana akış tek resimde\n", f"### 0.2 Ana akış tek resimde\n\n{FLOW}\n"
    )
    doc.write_text(text, encoding="utf-8")


def test_verify_requires_every_section_and_real_edges(project: Path) -> None:
    doc = project / "docs/architecture/README.md"
    run("write", doc, ".", cwd=project)

    empty = run("check", doc, ".", cwd=project)
    assert empty.returncode == 1 and "boş bölüm: 6. Çalışma zamanı" in empty.stdout

    good = (
        "```mermaid\nsequenceDiagram\n    actor Kullanici\n    Kullanici->>Api: istek\n"
        "    Api->>Store: save()\n```"
    )
    fill(doc, good)
    passed = run("check", doc, ".", cwd=project)
    assert passed.returncode == 0, passed.stdout
    assert "GEÇTİ · 0 hata · 7 açık soru" in passed.stdout and "Kullanici" in passed.stdout

    run("write", doc, ".", cwd=project)
    text = doc.read_text(encoding="utf-8")
    doc.write_text(
        text.replace("Api->>Store: save()", "Api->>Store: save()\n    Store->>User: yok"),
        encoding="utf-8",
    )
    wrong = run("check", doc, ".", cwd=project)
    assert wrong.returncode == 1
    assert "`app.db` ile `app.models` arasında import yok" in wrong.stdout


def test_hand_edited_block_is_reported(project: Path) -> None:
    doc = project / "docs/architecture/README.md"
    run("write", doc, ".", cwd=project)
    fill(doc, "Açık soru: ana akış.")
    text = doc.read_text(encoding="utf-8")
    doc.write_text(
        text.replace("n_app__api -->|1| n_app__db", "n_app__api -->|1| n_app__models_x"),
        encoding="utf-8",
    )

    out = run("check", doc, ".", cwd=project).stdout
    assert "`gen:components` bloğu koddan farklı" in out


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    """cli → core → store; web → core; util is a subpackage; Hub is referenced by many."""
    pkg = tmp_path / "shop"
    (pkg / "util").mkdir(parents=True)
    files = {
        "__init__.py": "",
        "core.py": '"""Order rules.\n\nMore text."""\n\n\n'
        'class Order:\n    """A customer order."""\n\n'
        "    def total(self):\n        return 1\n\n\nclass Cart:\n    def __init__(self):\n"
        "        self.order = Order()\n        self.owner: Customer | None = None\n\n\n"
        "class Customer:\n    pass\n",
        "store.py": '"""Persistence."""\nfrom shop.core import Order\n\n\nclass Store:\n'
        "    def save(self, order: Order):\n        pass\n",
        "cli.py": '"""Command line."""\nfrom shop.core import Order\n'
        "from shop.store import Store\n\n\n"
        "def main():\n    Store().save(Order())\n",
        "web.py": "from shop.core import Order\nfrom shop.util.fmt import money\n\n\nclass Page:\n"
        "    order: Order\n",
        "util/__init__.py": "",
        "util/fmt.py": '"""Money formatting."""\n\n\ndef money(x):\n    return str(x)\n',
    }
    for name, text in files.items():
        (pkg / name).write_text(text, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "shop"\n[project.scripts]\nshop = "shop.cli:main"\n', encoding="utf-8"
    )
    return tmp_path


def written(root: Path) -> str:
    doc = root / "docs/architecture/README.md"
    run("write", doc, ".", cwd=root)
    return doc.read_text(encoding="utf-8")


def block(text: str, name: str) -> str:
    start = text.index(f"<!-- gen:{name} -->")
    return text[start : text.index(f"<!-- /gen:{name} -->")]


def test_tour_orders_entry_points_then_fan_in_with_docstrings(shop: Path) -> None:
    tour = block(written(shop), "tour")

    assert tour.index("Komut `shop` → `shop.cli:main` — Command line.") < tour.index("| Sıra |")
    rows = [line for line in tour.splitlines() if line.startswith("| ") and "`shop." in line]
    assert [r.split("|")[2].strip() for r in rows] == [
        "`shop.core`",
        "`shop.store`",
        "`shop.util.fmt`",
    ]
    assert "| 1 | `shop.core` | 3 | 0 | Order rules. |" in tour  # only the first docstring line
    assert "| 3 | `shop.util.fmt` | 1 | 0 | Money formatting. |" in tour
    assert "`shop.cli`" not in "".join(rows)  # nothing imports cli


def test_tour_is_deterministic_and_keeps_text_outside(shop: Path) -> None:
    doc = shop / "docs/architecture/README.md"
    first = written(shop)
    note = "Elle yazılan not (kullanıcı, 2026-12-14)."
    doc.write_text(
        first.replace("### 0.1 Okuma sırası\n", f"### 0.1 Okuma sırası\n\n{note}\n"), "utf-8"
    )

    out = run("write", doc, ".", cwd=shop).stdout

    assert "değişen bloklar: yok" in out and note in doc.read_text(encoding="utf-8")


def test_package_diagram_nests_subpackages_and_counts_imports(shop: Path) -> None:
    packages = block(written(shop), "packages")

    assert 'subgraph n_shop__sg["shop"]' in packages
    assert 'n_shop__util["util<br/>2 modül"]' in packages
    assert "n_shop__self -.->|«import» 1| n_shop__util" in packages  # web → util.fmt
    assert "n_shop__util -->|" not in packages  # util imports nothing


def test_class_diagram_shows_composition_association_and_caps_size(tmp_path: Path) -> None:
    pkg = tmp_path / "big"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    classes = ["class Hub:\n    pass\n"]
    for i in range(15):
        classes.append(f"class Leaf{i:02d}:\n    hub: Hub\n")
    classes.append(
        "class Car:\n    wheel: Hub\n\n    def __init__(self):\n        self.engine = Hub()\n"
    )
    (pkg / "model.py").write_text("\n\n".join(classes), encoding="utf-8")
    (pkg / "a.py").write_text("import big.model\n", encoding="utf-8")
    (pkg / "b.py").write_text("import big.model\n", encoding="utf-8")

    text = block(written(tmp_path), "classes")
    overview, component = text.split("#### big")

    assert overview.count("    class ") == 12  # OVERVIEW_CLASSES of 17
    assert component.count("    class ") == 5  # MAX_CLASSES_PER_DIAGRAM
    assert "    Car *-- Hub : engine" in overview and "Leaf00 --> Hub : hub" in overview
    assert "12 sınıf daha gösterilmedi" in component and "`Leaf12`, +2" in component


def test_data_classes_stay_out_of_overview_and_are_listed_per_component(tmp_path: Path) -> None:
    pkg = tmp_path / "dd"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "model.py").write_text(
        "from dataclasses import dataclass\nfrom enum import Enum\n\n\n"
        "@dataclass\nclass Point:\n    x: int\n    y: int\n    z: int\n\n\n"
        "class Color(Enum):\n    RED = 1\n\n\n"
        "@dataclass\nclass Smart:\n    a: int\n\n    def go(self):\n        pass\n\n\n"
        "class Plain:\n    p: Point\n\n    def draw(self):\n        pass\n",
        encoding="utf-8",
    )
    for name in ("a", "b"):
        (pkg / f"{name}.py").write_text("from dd.model import Point, Plain\n", encoding="utf-8")

    text = block(written(tmp_path), "classes")
    overview, component = text.split("#### dd.model")

    assert "class Plain" in overview and "class Smart" in overview  # has behavior
    assert "class Point" not in overview and "--> Point" not in overview
    assert "class Point" not in component and "class Smart {" in component
    assert "Veri sınıfları (alan sayısı): `Point` (3)" in component
    assert "class Color" in component and "<<enumeration>> Color" in component  # plain enum: a box


def test_entry_points_with_the_same_target_share_one_row(shop: Path) -> None:
    pyproject = shop / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8") + 'sh = "shop.cli:main"\n', encoding="utf-8"
    )
    text = written(shop)

    assert "Komut `shop` (takma ad: `sh`) → `shop.cli:main`" in block(text, "tour")
    assert block(text, "tour").count("shop.cli:main") == 1
    assert "- Komut `shop` (takma ad: `sh`) → `shop.cli:main`" in block(text, "deployment")


def test_glossary_ranks_classes_by_references(shop: Path) -> None:
    glossary = block(written(shop), "glossary")

    rows = [line.split("|")[1].strip() for line in glossary.splitlines() if line.startswith("| `")]
    assert rows[0] == "`Order`" and "`Store`" in rows
    assert "| `Order` | 5 | `shop.core` | A customer order. |" in glossary


def test_sequence_checks_methods_and_module_imports(project: Path) -> None:
    doc = project / "docs/architecture/README.md"
    run("write", doc, ".", cwd=project)
    fill(doc, "```mermaid\nsequenceDiagram\n    Api->>Store: save()\n    Api->>Store: purge()\n```")
    wrong = run("check", doc, ".", cwd=project)
    assert wrong.returncode == 1 and "`Store` sınıfında `purge()` yok" in wrong.stdout
    assert "save()" not in wrong.stdout.split("HATA")[1]

    inherited = "```mermaid\nsequenceDiagram\n    Api->>User: greet()\n```"
    fill(doc, inherited)
    assert "greet" not in run("check", doc, ".", cwd=project).stdout


def test_sequence_requires_module_import_inside_one_component(tmp_path: Path) -> None:
    (tmp_path / "x" / "sub").mkdir(parents=True)
    (tmp_path / "x" / "sub" / "__init__.py").write_text("", encoding="utf-8")
    for pkg in ("x", "y", "z"):
        (tmp_path / pkg).mkdir(exist_ok=True)
        (tmp_path / pkg / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "x" / "sub" / "a.py").write_text(
        "class Alpha:\n    def run(self):\n        pass\n", "utf-8"
    )
    (tmp_path / "x" / "sub" / "b.py").write_text(
        "class Beta:\n    def run(self):\n        pass\n", "utf-8"
    )
    (tmp_path / "y" / "m.py").write_text("import x.sub.a\n", encoding="utf-8")
    (tmp_path / "z" / "n.py").write_text("import x.sub.a\n", encoding="utf-8")
    doc = tmp_path / "doc.md"
    run("write", doc, ".", cwd=tmp_path)
    fill(doc, "```mermaid\nsequenceDiagram\n    Alpha->>Beta: run()\n```")

    out = run("check", doc, ".", cwd=tmp_path)
    assert "`x.sub.a` ile `x.sub.b` arasında import yok" in out.stdout

    (tmp_path / "x" / "sub" / "a.py").write_text(
        "from x.sub.b import Beta\n\n\nclass Alpha:\n    pass\n", "utf-8"
    )
    run("write", doc, ".", cwd=tmp_path)
    assert "import etmiyor" not in run("check", doc, ".", cwd=tmp_path).stdout


def test_activity_diagram_names_must_exist(project: Path) -> None:
    doc = project / "docs/architecture/README.md"
    run("write", doc, ".", cwd=project)
    activity = (
        "```mermaid\nflowchart TD\n    %% activity\n    A[Başla] --> B{Kayıt var mı?}\n"
        '    B -->|evet| C["Store.save()"]\n    B -->|hayır| D["Api.handle()"]\n```'
    )
    fill(doc, activity)
    assert run("check", doc, ".", cwd=project).returncode == 0

    fill(doc, activity.replace("Store.save()", "Store.purge()").replace("Api.handle()", "nope()"))
    out = run("check", doc, ".", cwd=project).stdout
    assert "etkinlik: `Store.purge()` kodda yok" in out and "etkinlik: `nope()` kodda yok" in out


def test_tour_section_needs_a_flow_diagram(project: Path) -> None:
    doc = project / "docs/architecture/README.md"
    run("write", doc, ".", cwd=project)
    fill(doc, "Açık soru: ana akış.")
    text = doc.read_text(encoding="utf-8").replace(FLOW, "")
    doc.write_text(text, encoding="utf-8")

    assert "ana akış `sequenceDiagram`ı yok" in run("check", doc, ".", cwd=project).stdout


def test_sequence_method_check_sees_through_protocol_bases(project: Path) -> None:
    (project / "app" / "port.py").write_text(
        "from typing import Protocol\n\n\nclass Port(Protocol):\n    def send(self): ...\n",
        encoding="utf-8",
    )
    (project / "app" / "api.py").write_text(
        "from app.port import Port\nfrom app.db import Store\nfrom .models import User\n"
        "class Api:\n    port: Port\n",
        encoding="utf-8",
    )
    doc = project / "docs/architecture/README.md"
    run("write", doc, ".", cwd=project)
    fill(doc, "```mermaid\nsequenceDiagram\n    Api->>Port: send()\n    Api->>Port: fly()\n```")

    out = run("check", doc, ".", cwd=project).stdout
    assert "`Port` sınıfında `fly()` yok" in out and "`send()` yok" not in out


def tree(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for folder in {p.parent for p in root.rglob("*.py")} - {root}:
        init = folder / "__init__.py"
        if not init.exists():
            init.write_text("", encoding="utf-8")
    return root


def check_flow(root: Path, diagram: str) -> str:
    """Write the doc, put `diagram` into section 6, run check; returns its output."""
    doc = root / "doc.md"
    doc.unlink(missing_ok=True)
    run("write", doc, ".", cwd=root)
    fill(doc, diagram)
    return run("check", doc, ".", cwd=root).stdout


def seq(*lines: str) -> str:
    return "```mermaid\nsequenceDiagram\n" + "\n".join(f"    {x}" for x in lines) + "\n```"


def test_old_doc_without_tour_sections_keeps_text_and_passes_check(project: Path) -> None:
    doc = project / "old.md"
    doc.write_text(
        "# Eski\n\n<!-- gen:header -->\n<!-- /gen:header -->\n\n## 1. Giriş ve hedefler\n\n"
        "Elle yazıldı (kullanıcı, 2026-11-01).\n\n## 5. Yapı taşları\n\n"
        "<!-- gen:components -->\n<!-- /gen:components -->\n",
        encoding="utf-8",
    )

    run("write", doc, ".", cwd=project)
    out = run("check", doc, ".", cwd=project).stdout

    text = doc.read_text(encoding="utf-8")
    assert "Elle yazıldı (kullanıcı, 2026-11-01)." in text and "gen:tour" not in text
    assert "ana akış" not in out and "GEÇTİ" in out


def test_reexports_resolve_to_the_defining_module(tmp_path: Path) -> None:
    tree(
        tmp_path,
        {
            "p/__init__.py": "from .dbm import Db\n",
            "p/dbm.py": "class Db:\n    def run(self):\n        pass\n",
            "p/storage/__init__.py": "from .sqlite import Store\n",
            "p/storage/sqlite.py": "class Store:\n    def save(self):\n        pass\n",
            "p/svc.py": "from p.storage import Store\n\n\ndef go():\n    Store().save()\n",
            "p/top.py": "from p import Db\n\n\ndef go():\n    Db().run()\n",
        },
    )
    ok = check_flow(tmp_path, seq("svc->>Store: save()", "top->>Db: run()"))
    assert "GEÇTİ" in ok and "import yok" not in ok

    bad = check_flow(tmp_path, seq("svc->>Store: fly()", "top->>Db: fly()"))
    assert "`Store` sınıfında `fly()` yok" in bad and "`Db` sınıfında `fly()` yok" in bad


def test_duplicate_class_names_are_told_apart_by_imports(tmp_path: Path) -> None:
    tree(
        tmp_path,
        {
            "store/jobs.py": "class JobOutput:\n    def read(self):\n        pass\n",
            "tools/jobs.py": "class JobOutput:\n    def tail(self):\n        pass\n",
            "tools/user.py": "from tools.jobs import JobOutput\n\n\nx: JobOutput\n",
            "lonely/main.py": "x = 1\n",
        },
    )
    out = check_flow(
        tmp_path,
        seq("user->>JobOutput: tail()", "user->>JobOutput: read()", "main->>JobOutput: read()"),
    )

    assert "`JobOutput` sınıfında `read()` yok" in out
    assert out.count("HATA: diyagram") == 1  # tail() is fine; `main` is ambiguous: skipped
    glossary = block(written(tmp_path), "glossary")
    assert "`store.jobs`" in glossary and "`tools.jobs`" in glossary  # two distinct rows


def test_external_base_with_the_same_name_makes_methods_unknown(tmp_path: Path) -> None:
    tree(
        tmp_path,
        {
            "a/client.py": "import httpx\n\n\nclass Client(httpx.Client):\n    pass\n",
            "b/use.py": "from a.client import Client\n\n\nx: Client\n",
            "c/other.py": "x = 1\n",
        },
    )
    out = check_flow(tmp_path, seq("use->>Client: get()"))

    assert "HATA: diyagram" not in out


def test_sequence_labels_come_only_from_participants_and_actors_are_not_classes(
    project: Path,
) -> None:
    out = check_flow(
        project,
        seq(
            "actor Store",
            "participant Api",
            "Api->>Store: purge()",  # Store is an actor here: not the class
            "Api->>User: User(Store)",  # `Store` in the label must not rename User
        ),
    )

    assert "HATA: diyagram" not in out, out


def test_sequence_detection_survives_init_directive_and_checks_every_call(project: Path) -> None:
    body = "%%{init: {'theme': 'neutral'}}%%\nsequenceDiagram\n    Api->>Store: save(); purge()\n"
    out = check_flow(project, f"```mermaid\n{body}```")
    assert "`Store` sınıfında `purge()` yok" in out and "`save()` yok" not in out

    nested = check_flow(project, seq("Api->>Store: save(purge(1))", "Api->>Store: çağır(x)"))
    assert "`purge()` yok" not in nested  # argument, not a call on Store
    assert "`çağır()` yok" in nested and "`ağır()`" not in nested  # whole unicode identifier


def test_reverse_import_is_only_a_note_for_solid_arrows(project: Path) -> None:
    # app.api imports app.db; so Store -> Api points against the import
    solid = check_flow(project, seq("Store->>Api: handle()"))
    assert "HATA: diyagram" not in solid and "yalnız ters yönde import var" in solid

    dashed = check_flow(project, seq("Store-->>Api: handle()"))
    assert "HATA: diyagram" not in dashed and "ters yönde" not in dashed

    both = check_flow(project, seq("Store<<->>Api: handle()"))
    assert "HATA: diyagram" not in both


def test_package_participant_may_call_re_exported_class_methods(tmp_path: Path) -> None:
    tree(
        tmp_path,
        {
            "p/storage/__init__.py": "from .sqlite import Store\n",
            "p/storage/sqlite.py": "class Store:\n    def save(self):\n        pass\n",
            "p/svc.py": "from p import storage\n\n\nx = storage\n",
            "p/other.py": "x = 1\n",
        },
    )
    out = check_flow(tmp_path, seq("svc->>p.storage: save()", "svc->>p.storage: nope()"))

    assert "`p.storage` modülünde `nope()` yok" in out and "`save()` yok" not in out


def test_activity_prefixes_are_checked_against_classes_modules_and_libraries(
    project: Path,
) -> None:
    (project / "app" / "util.py").write_text("def helper():\n    pass\n", encoding="utf-8")
    api = project / "app" / "api.py"
    api.write_text("from app import util\n" + api.read_text(encoding="utf-8"), encoding="utf-8")
    flow = (
        "```mermaid\nflowchart TD\n    %% activity\n"
        '    A["Store.save()"] --> B["util.helper()"]\n'
        '    B --> C["asyncio.sleep()"]\n    C --> D["len()"]\n```'
    )
    ok = check_flow(project, flow)
    assert "HATA: diyagram" not in ok and "asyncio.sleep()" in ok  # library call: only a note

    typo = check_flow(project, flow.replace("Store.save()", "Stor.save()"))
    assert "etkinlik: `Stor.save()` kodda yok" in typo
    wrong = check_flow(project, flow.replace("util.helper()", "util.nothere()"))
    assert "etkinlik: `util.nothere()` kodda yok" in wrong
    assert "len()" not in check_flow(project, flow.replace("Store.save()", "Store.nope()"))


def test_activity_edges_keep_the_import_check(project: Path) -> None:
    (project / "app" / "lone.py").write_text(
        "class Lone:\n    def go(self):\n        pass\n", "utf-8"
    )
    base = '```mermaid\nflowchart TD\n    %% activity\n    A["Store.save()"] --> B["{}"]\n```'
    # db and models are both imported by app.api (it drives them): fine
    assert "HATA: diyagram" not in check_flow(project, base.format("User.greet()"))
    # nothing imports both db and lone: flagged
    out = check_flow(project, base.format("Lone.go()"))
    assert "`app.db` ile `app.lone` arasında import yok" in out


def test_node_ids_are_prefixed_and_dots_do_not_collide() -> None:
    spec = importlib.util.spec_from_file_location("archdoc_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["archdoc_under_test"] = module
    spec.loader.exec_module(module)

    assert module.node_id("end") == "n_end" and module.node_id("graph") == "n_graph"
    assert module.node_id("a.b") != module.node_id("a_b")


def test_package_diagram_collapses_when_there_are_too_many_nodes(tmp_path: Path) -> None:
    files = {f"top/sub{i:02d}/m.py": "x = 1\n" for i in range(40)}
    files["top/main.py"] = "import top.sub00.m\n"
    tree(tmp_path, files)

    packages = block(written(tmp_path), "packages")

    assert packages.count('["') + packages.count("\n    subgraph") <= 31
    assert "sub00" not in packages  # collapsed to a shallower level


def test_reading_order_prefers_behavior_near_entry_over_constant_tables(tmp_path: Path) -> None:
    files = {
        "rd/app.py": "from rd import core, strings\n\n\ndef main():\n    core.go()\n",
        "rd/core.py": "def go():\n    print(1)\n\n\ndef more():\n    print(2)\n",
        "rd/strings.py": 'GREETING = "hi"\n\n\ndef hello():\n    return "hi"\n',
        "rd/a.py": "from rd import core, strings\n",
        "rd/b.py": "from rd import strings\n",
        "rd/c.py": "from rd import strings\n",
        "rd/d.py": "from rd import strings\n",
    }
    tree(tmp_path, files)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "rd"\n[project.scripts]\nrd = "rd.app:main"\n', encoding="utf-8"
    )
    tour = block(written(tmp_path), "tour")

    assert tour.index("`rd.core`") < tour.index("`rd.strings`")  # 5 importers, but only data


def _load_script():
    spec = importlib.util.spec_from_file_location("archdoc_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _decode_like_page(embedded: str) -> str:
    return embedded.replace("<\\", "<")  # page: text.replace(/<\\/g, "<")


def test_render_fills_placeholders_and_keeps_markdown_lossless(tmp_path: Path) -> None:
    md = (
        "# T\n{{PROJECT}} {{DATE}}\n<script>x</script>\n<!-- c -->\n</script>\n"
        "yol <\\ ve <\\\\ ve $1 \\1\n"
    )
    doc = tmp_path / "README.md"
    doc.write_text(md, encoding="utf-8", newline="\n")
    done = run("render", doc, "--project", 'A&<b>"x', cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    out = tmp_path / "README.html"
    assert done.stdout.strip() == str(out)
    raw = out.read_bytes()
    assert b"\r" not in raw
    page = raw.decode("utf-8")
    assert "A&amp;&lt;b&gt;&quot;x" in page and "A&<b>" not in page
    # the template's own placeholders are gone; the Markdown's copies survive
    assert "{{COMMIT}}" not in page and "{{MARKDOWN}}" not in page
    assert "{{PROJECT}} {{DATE}}" in page
    start = page.index('<script type="text/markdown" id="source"')
    body = page[page.index(">", start) + 1 : page.index("</script>", start)]
    assert "</script" not in body and "<!--" not in body
    assert _decode_like_page(body).strip("\n") == md.strip("\n")


def test_render_pdf_without_browser_still_writes_html(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _load_script()
    monkeypatch.setattr(module, "find_browser", lambda: None)
    monkeypatch.chdir(tmp_path)
    doc = tmp_path / "d.md"
    doc.write_text("# x\n", encoding="utf-8")
    assert module.render([str(doc), "--pdf"]) == 0
    printed = capsys.readouterr().out
    assert (tmp_path / "d.html").is_file() and not (tmp_path / "d.pdf").exists()
    assert "PDF üretilemedi" in printed


def test_template_comments_have_no_inner_close() -> None:
    template = (SKILL_DIR / "references" / "arc42-template.md").read_text(encoding="utf-8")
    comments = re.findall(r"<!--(.*?)-->", template, re.DOTALL)
    assert comments and all("-->" not in c and "<!--" not in c for c in comments)
    assert "-->" not in re.sub(r"<!--.*?-->", "", template, flags=re.DOTALL)


def test_class_overview_is_names_only_clustered_by_component(tmp_path: Path) -> None:
    pkg = tmp_path / "p"
    for sub in ("a", "b"):
        (pkg / sub).mkdir(parents=True)
        (pkg / sub / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "a" / "m.py").write_text(
        "from typing import Protocol\n\n\nclass Port(Protocol):\n    def go(self): ...\n\n\n"
        "class A:\n    n: int = 0\n\n    def run(self):\n        pass\n",
        encoding="utf-8",
    )
    (pkg / "b" / "m.py").write_text(
        "from p.a.m import A, Port\n\n\nclass B:\n    a: A\n    port: Port\n\n"
        "    def work(self):\n        pass\n",
        encoding="utf-8",
    )
    overview = block(written(tmp_path), "classes").split("#### p")[0]
    assert "classDiagram\n    direction TB\n" in overview
    assert "    namespace ns_p_a {" in overview and "    namespace ns_p_b {" in overview
    assert "        class A\n" in overview and "        class B\n" in overview
    assert "<<interface>> Port" in overview
    assert "    B --> A : a" in overview
    assert "+run()" not in overview and "{\n        +" not in overview  # no members


def test_template_has_honest_names_and_about_section() -> None:
    template = (SKILL_DIR / "references" / "arc42-template.md").read_text(encoding="utf-8")
    assert template.index("## Bu doküman hakkında") < template.index("## 0. ")
    assert "### 5.1 Paket bağımlılık grafiği" in template
    assert "### 5.2 Modül bağımlılıkları (arc42 yapı taşı seviye 1)" in template
    assert "C4 Seviye 3" not in template and "### 5.4 Konteynerler (C4 Seviye 2)" in template
    for role in ("Yeni geliştirici", "Danışman", "Bakımcı"):
        assert f"| {role} |" in template
    assert "denetler" in template  # cross-view consistency sentence


def test_check_enforces_adr_quality_and_placeholder_rules(project: Path) -> None:
    doc = project / "docs/architecture/README.md"
    run("write", doc, ".", cwd=project)
    fill(doc, FLOW)
    assert run("check", doc, ".", cwd=project).returncode == 0
    base = doc.read_text(encoding="utf-8")

    def check(old: str, new: str) -> str:
        doc.write_text(base.replace(old, new), encoding="utf-8")
        return run("check", doc, ".", cwd=project).stdout

    assert "ADR satırı yok" in check("| SQLite |", "|  |")
    assert "ADR" not in check("| SQLite |", "| Açık soru: seçim |")
    assert "ADR tablosu yok" in check("| Bağlam | Karar |", "| Foo | Bar |")
    assert "yer tutucu" in check("## 12. Sözlük\n", "## 12. Sözlük\n\n(doldur)\n")
    with_table = base.replace(
        "## 10. Kalite gereksinimleri\n\nAçık soru: henüz bilinmiyor.\n",
        "## 10. Kalite gereksinimleri\n\n| Kalite | Kaynak/Uyaran | Ortam | Yanıt | Ölçü |\n"
        "|---|---|---|---|---|\n| hız | istek | yük | cevap | |\n| güven | hata | canlı | düzelt |"
        " Açık soru: süre |\n",
    )
    doc.write_text(with_table, encoding="utf-8")
    out = run("check", doc, ".", cwd=project).stdout
    assert "1. senaryoda Ölçü yok" in out and "2. senaryoda" not in out


def test_old_doc_without_about_section_skips_adr_and_quality_tables(project: Path) -> None:
    doc = project / "old.md"
    doc.write_text(
        "# Eski\n\n## 9. Mimari kararlar\n\nSerbest metin.\n\n## 10. Kalite gereksinimleri\n\n"
        "Serbest metin.\n",
        encoding="utf-8",
    )
    assert "GEÇTİ" in run("check", doc, ".", cwd=project).stdout


EVIL = (
    '"""<img src=https://tracker.example/p.png> <a href="java&#x09;script:alert(1)">x</a> '
    '<svg><set attributeName="href" to="javascript:alert(1)"/></svg> <b style="x" onclick=y>"""'
)


def test_code_derived_text_is_html_escaped_in_the_markdown(tmp_path: Path) -> None:
    pkg = tmp_path / "evil"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "a.py").write_text(f"{EVIL}\n\n\nclass K:\n    {EVIL}\n", encoding="utf-8")
    (pkg / "b.py").write_text("from evil.a import K\n\nK()\n", encoding="utf-8")
    text = written(tmp_path)
    assert "<img" not in text and "<set" not in text and "<svg" not in text and "<a " not in text
    assert "&lt;img src=https://tracker.example/p.png&gt;" in text

    doc = tmp_path / "docs/architecture/README.md"
    assert run("render", doc, "--project", "evil", cwd=tmp_path).returncode == 0
    page = (tmp_path / "docs/architecture/README.html").read_text(encoding="utf-8")
    start = page.index('<script type="text/markdown" id="source"')
    body = page[page.index(">", start) + 1 : page.index("</script>", start)]
    assert not re.search(r"<(img|set|svg|a)\b|<[^>]*\bon\w+=", body, re.IGNORECASE)


def test_markdown_safe_keeps_backticked_code_readable() -> None:
    module = _load_script()
    assert module.markdown_safe("a <b> & `ok_x` ![i](http://t)") == (
        "a &lt;b&gt; &amp; `ok_x` !\\[i\\](http://t)"
    )
    assert module.markdown_safe("`<img src=x>` ``<b>``") == "`&lt;img src=x&gt;` ``&lt;b&gt;``"
    assert "|" not in module._short("a|b").replace("\\|", "")


def test_template_escapes_raw_html_and_hardens_links() -> None:
    page = (SKILL_DIR / "references" / "report-template.html").read_text(encoding="utf-8")
    assert "renderer: { html:" in page and "escapeRawHtml" in page
    assert r"replace(/[\x00-\x20]/g, '')" in page


def test_print_pdf_drops_stale_pdf_and_cleans_its_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _load_script()
    page, pdf = tmp_path / "d.html", tmp_path / "d.pdf"
    page.write_text("x", encoding="utf-8")
    pdf.write_bytes(b"old")
    monkeypatch.setattr(module, "find_browser", lambda: "browser")
    seen: dict[str, object] = {}

    def fake_run(command: list[str], **kwargs: object) -> None:
        seen.update(kwargs=kwargs, command=command)
        seen["existed"] = pdf.exists()

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    assert module.print_pdf(page, pdf) is False  # browser produced nothing
    kwargs = seen["kwargs"]
    assert isinstance(kwargs, dict) and not kwargs.get("capture_output")
    assert kwargs["stdout"] is module.subprocess.DEVNULL and seen["existed"] is False
    command = seen["command"]
    assert isinstance(command, list)
    profile = next(a for a in command if a.startswith("--user-data-dir=")).split("=", 1)[1]
    assert not Path(profile).exists()


def test_project_name_reads_pyproject_with_fallbacks(tmp_path: Path) -> None:
    module = _load_script()
    (tmp_path / "pyproject.toml").write_text(
        '[tool.other]\nname = "wrong"\n[project]\nversion = "1"\nname = "right"\n', encoding="utf-8"
    )
    assert module.project_name(tmp_path) == "right"
    (tmp_path / "pyproject.toml").write_text('[tool.poetry]\nname = "poet"\n', encoding="utf-8")
    assert module.project_name(tmp_path) == "poet"
    (tmp_path / "pyproject.toml").write_text("[broken", encoding="utf-8")
    assert module.project_name(tmp_path) == tmp_path.name


def test_overview_namespace_never_equals_a_class_name(tmp_path: Path) -> None:
    pkg = tmp_path / "top"
    (pkg / "alpha").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "alpha" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "alpha" / "m.py").write_text(
        "class alpha:\n    def go(self): ...\n\n\nclass Other:\n    a: alpha\n", encoding="utf-8"
    )
    (pkg / "z.py").write_text("from top.alpha.m import alpha\n\nalpha()\n", encoding="utf-8")
    overview = block(written(tmp_path), "classes")
    assert "namespace ns_top_alpha {" in overview and "namespace alpha" not in overview


def test_class_diagram_visibility_stereotypes_multiplicity_and_composition_note(
    tmp_path: Path,
) -> None:
    pkg = tmp_path / "zoo"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "m.py").write_text(
        "from abc import ABC\nfrom enum import Enum\nfrom typing import Optional, Protocol\n\n\n"
        "class Mode(Enum):\n    A = 1\n\n    def label(self):\n        return 'a'\n\n\n"
        "class Port(Protocol):\n    def go(self): ...\n\n\n"
        "class Base(ABC):\n    def run(self): ...\n\n\n"
        "class Animal:\n    pass\n\n\nclass Boss:\n    pass\n\n\nclass Cage:\n    pass\n\n\n"
        "class Hut:\n    pass\n\n\nclass Keeper(Base):\n    _secret: int = 0\n\n"
        "    def __init__(self):\n        self.animals: list[Animal] = []\n"
        "        self.cages: dict[str, Cage] = {}\n        self.boss: Optional[Boss] = None\n"
        "        self.__hut = Hut()\n        self.mode: Mode = Mode.A\n\n"
        "    def feed(self):\n        pass\n\n    def _clean(self):\n        pass\n\n"
        "    def __wash(self):\n        pass\n\n\nclass Zoo:\n    keeper: Keeper\n    port: Port\n",
        encoding="utf-8",
    )
    (pkg / "n.py").write_text("from zoo.m import Zoo\n\nZoo()\n", encoding="utf-8")
    classes = block(written(tmp_path), "classes")
    box = classes[classes.index("#### zoo") :]
    assert "-_secret: int" in box
    assert "+feed()" in box and "-_clean()" in box and "-__wash()" in box and "+__init__" not in box
    assert "<<interface>> Port" in classes and "<<abstract>> Base" in classes
    assert "<<enumeration>> Mode" in box  # per-component diagram too, not only the overview
    assert 'Keeper --> "*" Animal : animals' in classes and 'Keeper --> "*" Cage : cages' in classes
    assert 'Keeper --> "0..1" Boss : boss' in classes and "Keeper *-- Hut : __hut" in classes
    assert classes.count("_bileşim: `__init__` içinde oluşturulan alan (sezgisel)._") >= 2


def test_multiplicity_reads_collections_and_optionals() -> None:
    m = _load_script().multiplicity
    assert m("list[X]", "X") == "*" and m("set[X]", "X") == "*" and m("tuple[X, ...]", "X") == "*"
    assert m("dict[str, X]", "X") == "*" and m("dict[X, str]", "X") == ""
    assert m("X | None", "X") == "0..1" and m("Optional[X]", "X") == "0..1"
    assert m("list[X] | None", "X") == "*" and m("'list[X]'", "X") == "*"
    assert m("X", "X") == "" and m("int | None", "X") == ""


def test_package_graph_uses_dashed_import_arrows_and_highlights_cycles(tmp_path: Path) -> None:
    pkg = tmp_path / "cy"
    for sub in ("a", "b", "c"):
        (pkg / sub).mkdir(parents=True)
        (pkg / sub / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "a" / "x.py").write_text(
        "from cy.b.y import Y\n\n\nclass X:\n    y: Y\n", encoding="utf-8"
    )
    (pkg / "a" / "x2.py").write_text("from cy.b.y import Y\n", encoding="utf-8")
    (pkg / "b" / "y.py").write_text(
        "class Y:\n    pass\n\n\nfrom cy.a.x import X\n", encoding="utf-8"
    )
    (pkg / "c" / "z.py").write_text("from cy.a.x import X\n", encoding="utf-8")
    text = block(written(tmp_path), "packages")
    assert "-.->|«import» 2|" in text and "-->|" not in text
    assert "classDef cycle" in text and "class n_cy__a,n_cy__b cycle" in text
    assert "_Import döngüsü (kırmızı kutular): `cy.a` ↔ `cy.b` (a→b 2, b→a 1)._" in text
    assert "n_cy__c" not in text.split("class ")[-1]  # c is not part of the cycle


def test_import_cycles_are_found_deterministically() -> None:
    module = _load_script()
    from collections import Counter

    edges = Counter({("a", "b"): 1, ("b", "c"): 1, ("c", "a"): 2, ("c", "d"): 1, ("e", "f"): 1})
    assert module.import_cycles(edges) == [["a", "b", "c"]]
    assert module.import_cycles(Counter({("a", "b"): 1})) == []


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def test_debt_lists_cycles_biggest_modules_share_and_untested_modules(tmp_path: Path) -> None:
    pkg = tmp_path / "d"
    (pkg / "a").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "a" / "__init__.py").write_text("from d.b import helper\n", encoding="utf-8")
    (pkg / "b.py").write_text(
        "from d.a.deep import go\n\n\ndef helper():\n    return go()  # TODO: x\n", encoding="utf-8"
    )
    (pkg / "a" / "deep.py").write_text(
        "import d.b\n\n\ndef go():\n    return d.b.helper() + 1\n" + "# pad\n" * 40,
        encoding="utf-8",
    )
    (pkg / "c.py").write_text("def solo():\n    return 1\n\n\ndef two():\n    return 2 + solo()\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_b.py").write_text("import d.b\nfrom d import c\n", encoding="utf-8")
    debt = block(written(tmp_path), "debt")

    assert "TODO/FIXME/HACK sayısı: `d.b` 1" in debt
    assert "- Paket: `d` ↔ `d.a` (d→a 1, a→d 2)" in debt
    assert "- Bileşen: `d.a` ↔ `d.b` (a→b 2, b→a 1)" in debt
    assert "| `d.a.deep` | 46 |" in debt and debt.index("`d.a.deep`") < debt.index("`d.c`")
    assert "| `d.a` | 48 | %79 |" in debt
    untested = debt.split("Testi olmayan modüller")[1]
    assert "`d.a.deep` (46 satır)" in untested and "`d.b`" not in untested
    assert "`d.c`" not in untested


def test_debt_says_so_without_tests(shop: Path) -> None:
    assert "Test dosyası bulunamadı." in block(written(shop), "debt")


def test_git_decisions_list_decision_files_and_dependency_commits(tmp_path: Path) -> None:
    (tmp_path / "docs/adr").mkdir(parents=True)
    (tmp_path / "docs/adr/0001-sqlite.md").write_text(
        "# SQLite seç\n\nNeden: basit.\n", encoding="utf-8"
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\nrequires-python = ">=3.11"\n'
        'dependencies = [\n  "httpx>=0.27",\n  "old",\n]\n',
        encoding="utf-8",
    )
    (tmp_path / "x.py").write_text("print(1)\n", encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "ilk")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\nrequires-python = ">=3.11"\n'
        'dependencies = [\n  "httpx>=0.28",\n  "rich",\n]\n',
        encoding="utf-8",
    )
    _git(tmp_path, "commit", "-q", "-am", "bağımlılık değişti")
    (tmp_path / "x.py").write_text("print(2)\n", encoding="utf-8")
    _git(tmp_path, "commit", "-q", "-am", "yalnız kod")

    text = written(tmp_path)
    decisions = block(text, "git-decisions")
    assert "`docs/adr/0001-sqlite.md` — SQLite seç" in decisions
    assert "bağımlılık değişti" in decisions and "`+rich`" in decisions and "`-old`" in decisions
    assert "`~httpx`" in decisions and "yalnız kod" not in decisions
    assert "Açık soru: kararların nedeni" not in decisions
    assert "Python `>=3.11` (pyproject: requires-python)" in block(text, "constraints")


def test_git_decisions_without_records_asks_for_the_reasons(shop: Path) -> None:
    decisions = block(written(shop), "git-decisions")
    assert "- yok" in decisions and "Açık soru: kararların nedeni" in decisions


def test_render_takes_commit_and_date_from_the_doc_header(tmp_path: Path) -> None:
    doc = tmp_path / "d.md"
    doc.write_text(
        "# T\n\n<!-- gen:header -->\n> Koddan üretildi: commit `abc1234`, 2026-01-02. x\n"
        "<!-- /gen:header -->\n",
        encoding="utf-8",
    )
    assert run("render", doc, cwd=tmp_path).returncode == 0
    page = (tmp_path / "d.html").read_text(encoding="utf-8")
    assert '<body data-project="' in page and 'data-commit="abc1234"' in page
    assert 'data-date="2026-01-02"' in page

    plain = tmp_path / "p.md"
    plain.write_text("# T\n", encoding="utf-8")
    run("render", plain, cwd=tmp_path)
    assert 'data-commit="-"' in (tmp_path / "p.html").read_text(encoding="utf-8")


def test_run_block_detects_install_run_and_test_commands(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "r"\n[project.scripts]\nr = "r.cli:main"\n[tool.pytest.ini_options]\n'
        'testpaths = ["tests"]\n',
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        '{"scripts": {"build": "x", "test": "y"}}', encoding="utf-8"
    )
    (tmp_path / "Makefile").write_text("VAR := 1\n.PHONY: lint\nlint:\n\techo\ntest-all:\n\techo\n")
    (tmp_path / "README.md").write_text(
        '# R\n\n```bash {title="x"}\n$ uv run python -m r serve  # başlat\ncd somewhere\n'
        "npm run build\npytest\n```\n\n~~~sh\nmake release-test\n~~~\n\n```python\n"
        "go test ./...\n```\n\n```\njust run it now\ngo func() test\ncargo test --all\n```\n"
        "\n````console\ndocker compose up\n````\n",
        encoding="utf-8",
    )
    (tmp_path / "r").mkdir()
    (tmp_path / "r" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "r" / "cli.py").write_text("def main():\n    pass\n", encoding="utf-8")
    run_text = block(written(tmp_path), "run")
    for row in (
        "| Kur | `uv sync` | uv.lock |",
        "| Çalıştır | `uv run r` | pyproject: scripts |",
        "| Test | `uv run pytest` | pyproject: pytest |",
        "| Betik | `npm run build` | package.json: scripts |",
        "| Test | `npm run test` | package.json: scripts |",
        "| Hedef | `make lint` | Makefile |",
        "| Test | `make test-all` | Makefile |",
        "| README | `uv run python -m r serve` | README.md |",
    ):
        assert row in run_text, row
    assert "cd somewhere" not in run_text and "VAR" not in run_text
    assert "| README | `uv run python -m r serve` | README.md |" in run_text  # comment stripped
    assert "`make release-test`" in run_text and "`cargo test --all`" in run_text
    assert "`docker compose up`" in run_text
    assert "go test ./..." not in run_text.replace("`go test ./...` | go.mod", "")
    assert "just run it" not in run_text and "go func" not in run_text
    assert run_text.count("`uv run pytest`") == 1 and "| README | `pytest`" not in run_text
    assert run_text.count("npm run build") == 1  # README duplicate is dropped


def test_run_block_is_honest_when_nothing_is_found(tmp_path: Path) -> None:
    tree(tmp_path, {"q/__init__.py": "", "q/a.py": "x = 1\n"})
    assert "algılanamadı" in block(written(tmp_path), "run")


def test_tour_ranks_by_fan_in_and_lists_wiring_hubs_apart(tmp_path: Path) -> None:
    files = {
        "w/__init__.py": "",
        "w/app.py": "from w import wire\n\n\ndef main():\n    wire.go()\n",
        "w/wire.py": "from w import a, b, c, d, core\n\n\ndef go():\n    core.run()\n",
        "w/core.py": "def run():\n    print(1)\n\n\ndef two():\n    print(2)\n",
        "w/a.py": "from w import core\n",
        "w/b.py": "from w import core\n",
        "w/c.py": "from w import core\n",
        "w/d.py": "from w import core\n",
    }
    tree(tmp_path, files)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "w"\n[project.scripts]\nw = "w.app:main"\n', encoding="utf-8"
    )
    tour = block(written(tmp_path), "tour")
    main_part, _, hub_part = tour.partition("**Bağlantı merkezleri**")
    assert "`w.core`" in main_part and "`w.wire`" not in main_part
    assert "| `w.wire` | 5 | 1 |" in hub_part


def test_glossary_adds_repeated_doc_terms_marked_as_document(tmp_path: Path) -> None:
    tree(tmp_path, {"g/__init__.py": "", "g/m.py": "class Order:\n    pass\n"})
    (tmp_path / "README.md").write_text(
        "# G\n\nGeçit akışı **Vardiya Defteri** ile işler. Sonra `ledger` yazılır.\n"
        "Vardiya Defteri tekrar. Bütün işler Kasa üzerinden; yine Kasa. `ledger` ve Order.\n"
        "```\nHiddenTerm HiddenTerm\n```\n",
        encoding="utf-8",
    )
    (tmp_path / "AGENTS.md").write_text("Kural: `ledger` değişmez.\n", encoding="utf-8")
    glossary = block(written(tmp_path), "glossary")
    assert "| `ledger` (belge) | 3 | `AGENTS.md`, `README.md` | — |" in glossary
    assert "`Kasa` (belge) | 2 |" in glossary and "HiddenTerm" not in glossary
    assert "`Order` (belge)" not in glossary and "| `Order` |" in glossary
    assert "Vardiya Defteri` (belge)" in glossary


def test_activity_and_sequence_with_start_end_loop_alt_and_returns_pass_check(
    project: Path,
) -> None:
    doc = project / "docs/architecture/README.md"
    run("write", doc, ".", cwd=project)
    flow = (
        "```mermaid\nsequenceDiagram\n    actor Kullanici\n    Kullanici->>Api: istek\n"
        "    loop her istek\n        Api->>Store: save()\n        Store-->>Api: tamam\n    end\n"
        "    alt başarılı\n        Api-->>Kullanici: cevap\n    else hata\n"
        "        Api-->>Kullanici: hata\n    end\n```\n\n"
        '```mermaid\nflowchart TD\n    %% activity\n    B([Başlangıç]) --> A["handle()"]\n'
        '    A --> D{"save() başarılı mı?"}\n    D -->|evet| E([Bitiş])\n    D -->|hayır| E\n```'
    )
    fill(doc, flow)
    out = run("check", doc, ".", cwd=project)
    assert out.returncode == 0, out.stdout


def test_template_comment_and_url_hardening_is_present() -> None:
    page = (SKILL_DIR / "references" / "report-template.html").read_text(encoding="utf-8")
    assert "SAFE_COMMENT" in page and r"(?!-?>)(?:(?!--!?>)[\s\S])*-->$" in page
    assert r"/--+!?>/g" in page  # isolateComments defuses --!> as well as -->
    assert r"^[\\/]{2}" in page  # protocol-relative and UNC urls are external
    assert "ALLOWED_TAGS" in page and "ALLOWED_ATTRS" in page
    for dropped in ("poster", "background", "ping"):
        assert f"'{dropped}'" not in page.split("const ALLOWED_ATTRS")[1].split("function scrub")[0]


def test_write_into_docs_folder_is_deterministic(tmp_path: Path) -> None:
    tree(tmp_path, {"g/__init__.py": "", "g/m.py": "class Order:\n    pass\n"})
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "notes.md").write_text("`Zeta` ve `Zeta` iki kez.\n", encoding="utf-8")
    doc = tmp_path / "docs" / "ARCH.md"
    run("write", doc, ".", cwd=tmp_path)
    first = doc.read_text(encoding="utf-8")
    again = run("write", doc, ".", cwd=tmp_path)
    assert "değişen bloklar: yok" in again.stdout and doc.read_text(encoding="utf-8") == first
    assert "`Zeta` (belge)" in first


def test_dependency_commits_diff_only_dependency_tables(tmp_path: Path) -> None:
    (tmp_path / "x.py").write_text("print(1)\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\nclassifiers = ["A"]\ndependencies = ["httpx>=1"]\n'
        '[project.scripts]\nx = "x:main"\n',
        encoding="utf-8",
    )
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "ilk")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\nclassifiers = ["A", "B"]\ndependencies = ["httpx>=1"]\n'
        '[project.scripts]\nx = "x:main"\ny = "x:other"\n',
        encoding="utf-8",
    )
    _git(tmp_path, "commit", "-q", "-am", "yalnız meta")
    (tmp_path / "package.json").write_text(
        '{"name": "p", "scripts": {"a": "b"}, "dependencies": {"left-pad": "^1"}}', encoding="utf-8"
    )
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "npm ekle")
    module = _load_script()
    rows = "\n".join(module.dependency_commits(tmp_path))
    assert "yalnız meta" not in rows
    assert "npm ekle" in rows and "`+left-pad`" in rows and "`+a`" not in rows
    assert "ilk" in rows and "`+httpx`" in rows and "classifiers" not in rows


def test_gen_block_closer_must_sit_on_its_own_line(tmp_path: Path) -> None:
    module = _load_script()
    text = "<!-- gen:a -->\nbody mentions <!-- /gen:a --> inline\nmore\n<!-- /gen:a -->\nafter\n"
    found = module.BLOCK.findall(text)
    assert found == [("a", "body mentions <!-- /gen:a --> inline\nmore\n")]


def test_tuple_multiplicity_and_one_relation_per_attribute(tmp_path: Path) -> None:
    m = _load_script().multiplicity
    assert m("tuple[B, ...]", "B") == "*" and m("tuple[B, int]", "B") == ""
    assert m("tuple[B]", "B") == "" and m("tuple[int, B]", "B") == ""

    pkg = tmp_path / "rel"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "m.py").write_text(
        "class B:\n    def go(self): ...\n\n\nclass A:\n    first: B\n    second: list[B]\n"
        "    _third: B | None\n\n    def run(self): ...\n",
        encoding="utf-8",
    )
    (pkg / "n.py").write_text("from rel.m import A, B\n", encoding="utf-8")
    classes = block(written(tmp_path), "classes")
    assert "A --> B : first" in classes and 'A --> "*" B : second' in classes
    assert 'A --> "0..1" B : _third' in classes
    assert "-_third" in classes and "+first" in classes  # private keeps its real name


def test_glossary_takes_bold_phrases_whole_and_drops_key_names(tmp_path: Path) -> None:
    tree(tmp_path, {"k/__init__.py": "", "k/m.py": "class Order:\n    pass\n"})
    (tmp_path / "README.md").write_text(
        "# K\n\nBasın **Ctrl+C** ya da **Enter**; sonra `Ctrl` ve `Ctrl` ile `Tab` `Tab`.\n"
        "Bu **Wiring Thing** önemli. Gerçekten de Wiring Thing her yerde; yine Wiring Thing.\n"
        "Ayrıca Wiring yalnız bir kez.\n",
        encoding="utf-8",
    )
    glossary = block(written(tmp_path), "glossary")
    assert "| `Wiring Thing` (belge) | 3 |" in glossary
    assert "`Wiring` (belge)" not in glossary and "`Thing` (belge)" not in glossary
    for key in ("Ctrl", "Enter", "Tab", "Ctrl+C"):
        assert f"`{key}` (belge)" not in glossary
