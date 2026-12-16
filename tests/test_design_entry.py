"""Entry file, sub-project documents, reading coverage and question language (modelless)."""

from pathlib import Path
from typing import Any

import pytest
from design_support import make_project

from openhood.cli import copy
from openhood.core import design_checks as dc
from openhood.core import design_entry as de
from openhood.core import design_guide as dg
from openhood.tools import skill as skill_module

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def builtin_skills(monkeypatch: pytest.MonkeyPatch, skills_home: Path) -> None:
    real = Path(skill_module.__file__).resolve().parent.parent / "skills"
    monkeypatch.setattr(skill_module, "BUILTIN_DIR", real)


@pytest.fixture(autouse=True)
def state_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dg, "STATE_HOME", tmp_path_factory.mktemp("guide-state"))


def monorepo(root: Path) -> str:
    """A yapit-like layout: no root README or manifest, a deep sandbox helper, a FastAPI app."""
    server = root / "server" / "backend"
    helper = server / "app" / "belge" / "lo_kum.py"
    helper.parent.mkdir(parents=True)
    helper.write_text('def run():\n    pass\n\nif __name__ == "__main__":\n    run()\n')
    (server / "app" / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")
    (server / "app" / "db.py").write_text("x = 1\n")
    (server / "scripts").mkdir()
    (server / "scripts" / "seed.py").write_text('if __name__ == "__main__":\n    pass\n')
    (root / "server" / "README.md").write_text("# server\n")
    (root / "client").mkdir()
    (root / "client" / "package.json").write_text("{}\n")
    (root / "client" / "README.md").write_text("# client\n")
    return (
        "## Modüller (satır, sınıflar)\n"
        "- server/backend/app/belge/lo_kum.py (5)\n"
        "- server/backend/app/main.py (2)\n"
        "- server/backend/scripts/seed.py (2)\n"
        "\n## Giriş noktaları\n- yok\n"
        "- __main__: server/backend/app/belge/lo_kum.py\n"
        "- __main__: server/backend/scripts/seed.py\n"
        "\n## Okuma sırası (çok modülün dayandığı yerler)\n- app.db (40): engine\n"
    )


def rel(root: Path, paths: list[Path]) -> list[str]:
    return [p.relative_to(root).as_posix() for p in paths]


def new_guide(root: Path) -> dg.DesignGuide:
    skill = dg.builtin_skill()
    assert skill is not None
    return dg.DesignGuide(root, request="x", skill=skill, ask_tool=True)


def test_a_web_app_beats_a_deep_helper_script(tmp_path: Path) -> None:
    facts = monorepo(tmp_path)

    ranked = rel(tmp_path, de.entry_candidates(tmp_path, facts))

    assert ranked[0] == "server/backend/app/main.py"
    assert ranked.index("server/backend/app/belge/lo_kum.py") > 0


def test_a_monorepo_gets_the_sub_projects_documents(tmp_path: Path) -> None:
    monorepo(tmp_path)

    found = rel(tmp_path, de.project_documents(tmp_path, 3))

    assert found == ["client/README.md", "client/package.json", "server/README.md"]


def test_a_root_readme_means_no_sub_project_search(tmp_path: Path) -> None:
    monorepo(tmp_path)
    (tmp_path / "README.md").write_text("# root\n")

    assert de.project_documents(tmp_path, 3) == []


def test_pyproject_scripts_and_package_mains_rank_high(tmp_path: Path) -> None:
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "cli.py").write_text("def main(): ...\n")
    (tmp_path / "src" / "pkg" / "__main__.py").write_text("")
    (tmp_path / "pyproject.toml").write_text('[project.scripts]\ntool = "pkg.cli:main"\n')

    ranked = rel(tmp_path, de.entry_candidates(tmp_path, ""))

    assert ranked[0] == "src/pkg/cli.py" and "src/pkg/__main__.py" in ranked


def test_must_read_of_a_monorepo_has_app_main_and_not_the_helper_first(tmp_path: Path) -> None:
    guide = new_guide(tmp_path)
    guide.facts = monorepo(tmp_path)

    reading = guide._pick_reading()

    assert "server/backend/app/main.py" in reading
    assert reading[0] != "server/backend/app/belge/lo_kum.py"
    assert "server/README.md" in reading and len(reading) <= 6


def test_two_gaps_from_one_source_become_one_question() -> None:
    card = dc.parse_card(
        "HİKÂYE KARTI\nAmaç: x (belge: README.md)\nKullanıcı: y (belge: README.md)\n"
        "Ana akış: a (kod)\nKısıt: `lo_kum.py` kumu şart (çıkarım: app/lo_kum.py)\n"
        "Tür: t (kod)\nKararlar:\n- `lo_kum.py` kum kurar — neden: bilinmiyor\n"
        "- Veritabanı seçimi — neden: bilinmiyor\nTerimler:\n"
    )

    gaps = dc.compute_gaps(card, confirmed=True)

    askable = [g.slot for g in gaps if g.ask]
    assert askable.count("karar") == 1 and "kısıt" in askable
    assert [g.slot for g in gaps if not g.ask] == ["karar"]  # kept: it goes to the ledger


def test_technical_questions_are_rejected_and_product_ones_pass() -> None:
    for bad in (
        "[kalite] `lo_kum.py` en uzun dönüşüm kaç sn olmalı?",
        "[kalite] lo_kum.py kaç sn sürmeli?",
        "[kısıt] kum_hazir_mi() yoksa ne olsun?",
    ):
        asked = dc.parse_question(bad, ["30 sn", "90 sn"])
        assert any("product language" in p for p in asked.problems), bad
    good = dc.parse_question("[kalite] Belge dönüşümü en çok kaç saniye sürmeli?", ["30", "90"])
    assert not good.problems


# --- reading plan ------------------------------------------------------------------------


def package(name: str, project: str, lines: int, **extra: object) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": name,
        "project": project,
        "lang": "python",
        "files": max(lines // 100, 2),
        "lines": lines,
        "fan_in": 0,
        "fan_out": 5,
        "uses": [],
        "used_by": [],
        "representatives": [
            {"file": f"{name}/m{i}.py", "why": "x", "lines": 100} for i in range(8)
        ],
        "endpoints": 0,
        "models": 0,
        "jobs": 0,
        "entries": 0,
        "screen": False,
    }
    return {**base, **extra}


def yapit_like() -> dict[str, Any]:
    """Infrastructure everybody imports, plus the packages that carry the product."""
    packages = [
        package("be/app/services", "be", 80_000, fan_in=600, fan_out=900),
        package("be/app", "be", 20_000, fan_in=1000, fan_out=50, models=400),
        package("be/app/api", "be", 30_000, fan_in=10, fan_out=400, endpoints=668),
        package("be/app/yonetim", "be", 10_000, fan_in=5, fan_out=60, endpoints=53, entries=1),
        package("fe/src/pages", "fe", 33_000, fan_in=40, fan_out=2000, screen=True),
        package("fe/electron", "fe", 24_000, fan_in=19, fan_out=100, entries=1),
        package("fe/src/lib", "fe", 9_000, fan_in=600, fan_out=20),  # imported by all, does little
        package("fe/src/components", "fe", 9_600, fan_in=560, fan_out=100),
        package("fe/src/hooks", "fe", 3_600, fan_in=240, fan_out=60),
        package("be/app/repositories", "be", 14_000, fan_in=650, fan_out=60),
        package("be/app/belge", "be", 32_000, fan_in=200, fan_out=300),
        package("be/scripts", "be", 21_000),
    ]
    return {"packages": packages, "files": 1200}


def test_the_plan_prefers_screens_endpoints_and_models_over_shared_helpers() -> None:
    plan = de.reading_plan(yapit_like())

    ids = [p.id for p in plan.packages]
    assert len(ids) == de.MAX_PACKAGES
    for wanted in ("fe/src/pages", "be/app/api", "be/app/services", "be/app", "be/app/yonetim"):
        assert wanted in ids, wanted
    assert "fe/electron" in ids  # an entry carrier
    assert "fe/src/lib" not in ids and "fe/src/hooks" not in ids  # helpers lose
    assert plan.skipped == 12 - de.MAX_PACKAGES


def test_every_sub_project_gets_its_api_model_screen_and_domain_package() -> None:
    structure = yapit_like()
    structure["packages"].append(package("tiny/app", "tiny", 400, models=2))  # a small sub-project

    ids = [p.id for p in de.reading_plan(structure, limit=10).packages]

    assert "tiny/app" in ids
    assert {"be/app/api", "be/app", "fe/src/pages"} <= set(ids)


def test_packages_under_the_line_floor_are_left_out_when_enough_remain() -> None:
    structure = yapit_like()
    structure["packages"].append(package("be/tiny", "be", 120, files=3))

    assert "be/tiny" not in [p.id for p in de.reading_plan(structure).packages]


def test_plan_counts_and_samples_come_from_the_whole_package() -> None:
    structure = yapit_like()
    structure["packages"][2].update(
        endpoint_paths=["/jobs", "/announcements"], model_names=["Job"], job_names=[]
    )

    api = next(p for p in de.reading_plan(structure).packages if p.id == "be/app/api")

    assert (
        api.endpoints == 668
        and "668 endpoints (e.g. /jobs, /announcements)" in de.package_facts(api)
    )


def test_a_long_file_comes_with_its_outline() -> None:
    structure = yapit_like()
    reps = structure["packages"][0]["representatives"]
    reps[0].update(file="be/app/services/archive_service.py", lines=4060, outline=["L10 class A"])

    pkg = next(p for p in de.reading_plan(structure).packages if p.id == "be/app/services")

    assert pkg.outlines == (("be/app/services/archive_service.py", ("L10 class A",)),)


def test_a_small_project_keeps_its_packages() -> None:
    structure = {"packages": [package("a", "p", 200), package("b", "p", 150)], "files": 9}

    assert len(de.reading_plan(structure).packages) == 2


def test_a_project_without_packages_gets_the_usual_files_as_one_package(tmp_path: Path) -> None:
    guide = new_guide(tmp_path)
    make_project(tmp_path)

    assert de.reading_plan({"packages": [], "files": 0}).packages == ()
    assert "README.md" in guide._pick_reading()  # the fallback package is built from these


def test_readme_age_needs_git_and_a_readme(tmp_path: Path) -> None:
    assert de.readme_age(tmp_path) is None
    (tmp_path / "README.md").write_text("# x\n", encoding="utf-8")
    assert de.readme_age(tmp_path) is None  # no git history
    assert not de.readme_is_stale(None) and de.readme_is_stale(120) and not de.readme_is_stale(10)


def test_the_digest_names_entries_endpoints_models_and_dependencies() -> None:
    structure = {
        "entry_points": [{"file": "app/main.py", "kind": "web-app"}],
        "counts": {"api_endpoints": 2, "data_models": 1, "background_jobs": 0},
        "top_endpoint_files": [{"file": "app/api.py", "count": 2}],
        "data_models": [{"name": "Order", "kind": "sqlalchemy"}],
        "background_jobs": [],
        "projects": [{"path": "srv", "dependencies": ["fastapi", "celery"]}],
    }

    digest = de.structure_digest(structure)

    assert "app/main.py (web-app)" in digest and "most in: app/api.py 2" in digest
    assert "Order (sqlalchemy)" in digest and "Dependencies of srv: fastapi, celery" in digest


def test_each_interview_question_carries_a_why_line(tmp_path: Path) -> None:
    guide = new_guide(tmp_path)
    guide.texts = copy.DESIGN_TEXTS

    why = guide.question_why("[kalite] Ne kadar hızlı olmalı?")

    assert "koddan çıkarılamaz" in why
    assert guide.question_why("Ne kadar hızlı olmalı?") == ""


def test_a_long_file_is_skimmed_at_its_definitions_and_a_short_one_given_whole(
    tmp_path: Path,
) -> None:
    body = "\n".join(f"def f{i}():\n    return {i}" for i in range(400))
    (tmp_path / "big.py").write_text(body, encoding="utf-8")
    (tmp_path / "small.py").write_text("a = 1\nb = 2\n", encoding="utf-8")
    outline = tuple(f"L{1 + 2 * i} def f{i}" for i in range(400))

    shown, total = de.skim(tmp_path, "big.py", outline)
    whole, small_total = de.skim(tmp_path, "small.py")

    assert total == 800 and shown.count("\n") < 140 and "   ..." in shown
    assert "def f0" in shown and "def f399" in shown or "def f350" in shown  # spread over the file
    assert whole.splitlines()[0].strip().endswith("a = 1") and small_total == 3
    assert de.skim(tmp_path, "missing.py") == ("", 0)
