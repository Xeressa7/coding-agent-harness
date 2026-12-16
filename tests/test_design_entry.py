"""Entry file, sub-project documents, reading coverage and question language (modelless)."""

from pathlib import Path

import pytest
from design_support import CARD, make_project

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


# --- reading coverage and the basis line --------------------------------------------------


def test_coverage_groups_split_the_dominant_package() -> None:
    lines = [f"- svc/app/{pkg}/m{i}.py (3)" for pkg in ("a", "b", "c") for i in range(10)]
    facts = "## Modüller (satır, sınıflar)\n" + "\n".join(lines) + "\n\n## Giriş noktaları\n"

    groups = de.coverage_groups(facts)

    assert set(groups) == {"svc/app/a", "svc/app/b", "svc/app/c"}
    assert de.uncovered(groups, {"svc/app/a/m1.py"}) == ["svc/app/b", "svc/app/c"]
    assert de.coverage_groups("## Modüller\n- a.py (1)\n") == {}


def coverage_guide(root: Path, read: set[str]) -> dg.DesignGuide:
    make_project(root)
    guide = new_guide(root)
    guide.stage = "story"
    lines = [f"- svc/app/{pkg}/m{i}.py (3)" for pkg in ("a", "b", "c") for i in range(10)]
    guide.facts = "## Modüller (satır, sınıflar)\n" + "\n".join(lines) + "\n\n## Giriş noktaları\n"
    guide.read_paths = set(read)
    return guide


async def test_a_card_is_refused_while_packages_are_unread(tmp_path: Path) -> None:
    guide = coverage_guide(tmp_path, {"svc/app/a/m1.py"})

    move = await guide._advance_story(CARD)

    assert move.question is None and "svc/app/b, svc/app/c" in move.prompt


async def test_after_the_rounds_the_run_continues_and_says_what_was_not_read(
    tmp_path: Path,
) -> None:
    guide = coverage_guide(tmp_path, {"svc/app/a/m1.py"})

    await guide._advance_story(CARD)
    await guide._advance_story(CARD)
    move = await guide._advance_story(CARD)

    assert move.question is not None
    guide.texts = copy.DESIGN_TEXTS
    shown = guide._story_ask().question
    assert "Dayanak: 1 dosya okundu" in shown and "Okunmayan: svc/app/b, svc/app/c" in shown


async def test_full_coverage_is_accepted(tmp_path: Path) -> None:
    guide = coverage_guide(tmp_path, {"svc/app/a/m1.py", "svc/app/b/m1.py", "svc/app/c/m1.py"})

    move = await guide._advance_story(CARD)

    assert move.question is not None
    guide.texts = copy.DESIGN_TEXTS
    assert "Okunmayan" not in guide._story_ask().question


def test_each_interview_question_carries_a_why_line(tmp_path: Path) -> None:
    guide = new_guide(tmp_path)
    guide.texts = copy.DESIGN_TEXTS

    why = guide.question_why("[kalite] Ne kadar hızlı olmalı?")

    assert "koddan çıkarılamaz" in why
    assert guide.question_why("Ne kadar hızlı olmalı?") == ""
