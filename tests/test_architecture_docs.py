"""Yerleşik `architecture-docs` skill'i: olgular, üretilen bloklar, ok denetimi."""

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


def test_builtin_skill_is_valid_and_found_last(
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
    assert shadowed is not None and shadowed.source == "project"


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
    assert "## 12. Sözlük" in text and "app_api -->|2| app_db" not in text
    assert "app_api -->|1| app_db" in text and "Base <|-- User" in text
    assert (
        "Api --> Store" in text and 'class Store["Store (app.db)"]' in text and "`app.db` 1" in text
    )  # ilişki ve TODO sayısı

    note = "Uygulama kullanıcıları selamlar (kullanıcı, 2026-11-29)."
    doc.write_text(
        text.replace("## 1. Giriş ve hedefler\n", f"## 1. Giriş ve hedefler\n\n{note}\n"),
        encoding="utf-8",
    )
    (project / "app" / "cache.py").write_text("from app import db\n", encoding="utf-8")
    second = run("write", doc, ".", cwd=project)

    updated = doc.read_text(encoding="utf-8")
    assert "güncellendi" in second.stdout and "components" in second.stdout
    assert note in updated and "app_cache -->|1| app_db" in updated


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
    text = text.replace("## 6. Çalışma zamanı\n", f"## 6. Çalışma zamanı\n\n{extra}\n")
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
    assert "GEÇTİ · 0 hata · 5 açık soru" in passed.stdout and "Kullanici" in passed.stdout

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
        text.replace("app_api -->|1| app_db", "app_api -->|1| app_models_x"), encoding="utf-8"
    )

    out = run("check", doc, ".", cwd=project).stdout
    assert "`gen:components` bloğu koddan farklı" in out
