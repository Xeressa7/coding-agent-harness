"""Every project walk stays out of folder links: no file from outside, no endless loop."""

import importlib.util
import json
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

from openhood.cli import mentions
from openhood.cli.desktop import compare, memory
from openhood.core import dependencies, dependency_lookup, design_entry, design_guide
from openhood.environments import links
from openhood.tools import hints, paths, skill

Link = Callable[[Path, Path], None]
SCRIPTS = Path(skill.__file__).parents[1] / "skills" / "architecture-docs" / "scripts"


def write(path: Path, text: str = "x\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def root(tmp_path: Path, dir_link: Link) -> Path:
    """A project with one link out and two links back to itself, which multiply at every level."""
    base = tmp_path / "project"
    write(base / "docs" / "plan.md", "# plan\n")
    write(base / "app" / "main.py", "import requests\n")
    write(base / "app" / "deep" / "__init__.py", "")
    outside = tmp_path / "outside"
    write(outside / "plan-secret.md", "# secret\n")
    write(outside / "secret.py", "import secretlib\n")
    write(outside / "adr" / "0001.md", "# secret\n")
    write(outside / "schema.prisma", "model Secret {\n}\n")
    write(outside / "package.json", json.dumps({"dependencies": {"secretdep": "1"}}))
    dir_link(outside, base / "docs" / "out")
    dir_link(base, base / "loop1")
    dir_link(base, base / "app" / "loop2")
    return base


def bounded[T](work: Callable[[], T]) -> T:
    """The result of `work`; a walk that does not end fails instead of blocking the run."""
    found: list[T] = []
    worker = threading.Thread(target=lambda: found.append(work()), daemon=True)
    worker.start()
    worker.join(30)
    assert found, "the walk did not end"
    return found[0]


def clean(found: object) -> bool:
    text = str(found)
    return not any(word in text for word in ("secret", "loop1/", "loop2/", "loop1\\", "loop2\\"))


def script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"walk_{name}", SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_walk_lists_a_link_but_does_not_enter_it(root: Path) -> None:
    seen = bounded(lambda: {f.relative_to(root).as_posix(): (d, n) for f, d, n in links.walk(root)})
    assert set(seen) == {".", "app", "app/deep", "docs"}
    assert seen["."] == (["app", "docs", "loop1"], [])
    assert seen["docs"] == (["out"], ["plan.md"])


def test_walk_honours_removed_names_and_enters_a_linked_root(root: Path, dir_link: Link) -> None:
    dir_link(root, root.parent / "alias")
    seen: list[str] = []
    for folder, dirs, _ in links.walk(root.parent / "alias"):
        seen.append(folder.name)
        dirs[:] = [d for d in dirs if d != "app"]
    assert seen == ["alias", "docs"]


def test_mentions(root: Path) -> None:
    found = bounded(lambda: mentions.project_files(root))
    assert "app/main.py" in found and clean(found)


def test_mentions_leave_out_what_git_lists_behind_a_link(root: Path) -> None:
    links.remove_link(root / "loop1")  # without the loops git ends, and lists `docs/out/...`
    links.remove_link(root / "app" / "loop2")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    found = mentions.project_files(root)
    assert "docs/plan.md" in found and clean(found)


def test_missing_path_hints(root: Path) -> None:
    same = hints._same_name  # pyright: ignore[reportPrivateUsage]
    assert bounded(lambda: same(root, "main.py", want_dir=False)) == ["app/main.py"]
    assert bounded(lambda: same(root, "secret.py", want_dir=False)) == []


def test_search_fallback(root: Path) -> None:
    found = bounded(lambda: list(paths.walk_files(root, root, None)))
    assert "app/main.py" in found and clean(found)


def test_design_guide_reading_list(root: Path) -> None:
    named = design_guide._named_documents  # pyright: ignore[reportPrivateUsage]
    found = bounded(lambda: [p.name for p in named(root)])
    assert found == ["plan.md"]


def test_design_entry_folders(root: Path) -> None:
    walk = design_entry._walk  # pyright: ignore[reportPrivateUsage]
    found = bounded(lambda: [p.relative_to(root).as_posix() for p in walk(root, 6)])
    assert found == ["app", "docs", "app/deep"]


def test_skill_files(root: Path) -> None:
    write(root / "SKILL.md", "---\ndescription: d\n---\n")
    found = bounded(lambda: skill.Skill("s", "d", root / "SKILL.md", "project").files())
    assert found == ["app/deep/__init__.py", "app/main.py", "docs/plan.md"]


def test_dependency_scan(root: Path) -> None:
    write(root / "package.json", json.dumps({"dependencies": {"real": "1"}}))
    found = bounded(lambda: dependencies.scan(root))
    assert {d.name for d in found.dependencies} == {"real"}
    imports = dependency_lookup._python_imports  # pyright: ignore[reportPrivateUsage]
    assert bounded(lambda: dict(imports(root))) == {"requests": 1}


def test_desktop_memory_and_compare(root: Path) -> None:
    write(root / "context.yaml", "memory_path: docs\n")
    state = bounded(lambda: memory.load_memory(root, layer_on=True))
    assert [n.rel for n in state.notes] == ["plan.md"]
    found = bounded(lambda: [p.as_posix() for p, _ in compare.project_files(root)])
    assert found and clean([f.removeprefix(root.as_posix()) for f in found])


def test_archdoc_scripts(root: Path) -> None:
    archdoc, structure = script("archdoc"), script("structure")
    write(root / "tests" / "test_x.py", "import app\n")
    write(root / "k8s" / "a.yaml")
    facts = bounded(lambda: archdoc.collect(root))
    assert facts.modules and clean(list(facts.modules))
    for work in (
        archdoc.test_files,
        archdoc.decision_files,
        archdoc.sub_projects,
        archdoc.deployment_files,
        archdoc.detect_type,
        archdoc._type_files,
        structure.walk,
        structure._prisma_files,
    ):
        assert clean(bounded(lambda work=work: work(root))), work.__name__
    assert archdoc.deployment_files(root) == ["k8s/a.yaml"]
    assert archdoc.test_files(root) == [root / "tests" / "test_x.py"]


def test_archdoc_scripts_stay_standalone() -> None:
    for name in ("archdoc", "structure"):
        assert "openhood." not in "".join(
            line
            for line in (SCRIPTS / f"{name}.py").read_text(encoding="utf-8").splitlines()
            if line.startswith(("import ", "from "))
        )
