"""`archdoc.py structure`: modelless packages, import graph, entries, endpoints, models, jobs."""

import contextlib
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from design_support import make_monorepo

from openhood.tools import skill

SCRIPT = (
    Path(skill.__file__).resolve().parent.parent / "skills/architecture-docs/scripts/archdoc.py"
)


def structure(root: Path) -> dict[str, Any]:
    out = subprocess.run(
        [sys.executable, str(SCRIPT), "structure", str(root)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=20,
    )
    return json.loads(out.stdout)


@pytest.fixture
def repo(tmp_path: Path) -> dict[str, Any]:
    return structure(make_monorepo(tmp_path))


def packages(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["id"]: p for p in data["packages"]}


def test_the_monorepo_splits_into_packages_of_both_sub_projects(repo: dict[str, Any]) -> None:
    found = packages(repo)

    assert {"server/app/api", "server/app/services", "client/src", "client/api"} <= set(found)
    assert {p["path"] for p in repo["projects"]} == {"server", "client"}
    assert repo["languages"] == {"python": 20, "typescript": 7, "javascript": 1}


def test_tests_and_tool_folders_are_not_packages(repo: dict[str, Any]) -> None:
    ids = " ".join(packages(repo))

    assert "scripts" not in ids and "tests" not in ids
    assert repo["tests"] == {"python": 1}


def test_import_graph_links_packages(repo: dict[str, Any]) -> None:
    found = packages(repo)

    assert "server/app/services" in found["server/app/api"]["uses"]
    assert "server/app/api" in found["server/app/services"]["used_by"]
    assert found["server/app/services"]["representatives"][0]["file"].startswith(
        "server/app/services/"
    )


def test_entries_endpoints_models_and_jobs_are_found(repo: dict[str, Any]) -> None:
    entries = {e["file"]: e["kind"] for e in repo["entry_points"]}
    assert entries["server/app/main.py"] == "web-app"
    assert entries["client/src/main.tsx"] == "main"
    routes = {(e["method"], e["path"]) for e in repo["api_endpoints"]}
    assert {("GET", "/orders"), ("POST", "/orders"), ("GET", "/health")} <= routes
    models = {m["name"]: m["kind"] for m in repo["data_models"]}
    assert models["Order"] == "sqlalchemy" and models["Invoice"] == "sqlalchemy"
    assert [j["kind"] for j in repo["background_jobs"]] == ["celery"]
    assert repo["counts"]["api_endpoints"] == 3


def test_dependencies_come_from_the_manifests(repo: dict[str, Any]) -> None:
    deps = {p["path"]: p["dependencies"] for p in repo["projects"]}

    assert {"fastapi", "sqlalchemy"} <= set(deps["server"])
    assert {"react", "axios"} <= set(deps["client"])


def test_node_and_java_entries(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(
        '{"name": "x", "main": "dist/cli.js", "bin": {"x": "src/cli.ts"}}', encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src/cli.ts").write_text("export const run = 1;\n", encoding="utf-8")
    (tmp_path / "src/index.ts").write_text("export * from './cli';\n", encoding="utf-8")
    java = tmp_path / "svc/src/main/java/com/acme"
    java.mkdir(parents=True)
    (tmp_path / "svc/pom.xml").write_text("<project/>", encoding="utf-8")
    (java / "App.java").write_text(
        "package com.acme;\n@SpringBootApplication\npublic class App {\n"
        "  public static void main(String[] a) {}\n}\n",
        encoding="utf-8",
    )
    (java / "Hello.java").write_text(
        'package com.acme;\nimport com.acme.App;\n@GetMapping("/hi")\nclass Hello {}\n',
        encoding="utf-8",
    )

    data = structure(tmp_path)

    entries = {e["file"]: e["kind"] for e in data["entry_points"]}
    assert entries["src/cli.ts"] == "package-main" and entries["src/index.ts"] == "main"
    assert entries["svc/src/main/java/com/acme/App.java"] == "spring-boot"
    assert data["languages"]["java"] == 2
    assert ("GET", "/hi") in {(e["method"], e["path"]) for e in data["api_endpoints"]}


def test_minified_bundles_are_not_source(tmp_path: Path) -> None:
    make_monorepo(tmp_path)
    (tmp_path / "client/src/vendor-12345678abcdef.js").write_text("a" * 5000, encoding="utf-8")

    data = structure(tmp_path)

    assert data["languages"]["javascript"] == 1


def test_client_calls_bases_roots_and_asyncio_tasks(tmp_path: Path) -> None:
    make_monorepo(tmp_path)
    (tmp_path / "client/src/net.ts").write_text(
        "import axios from 'axios';\naxios.get('/api/x', { params: 1 });\n"
        "app.get('/real', (req, res) => res.send(1));\n",
        encoding="utf-8",
    )
    (tmp_path / "server/app/boot.py").write_text(
        "import asyncio\n\n\nasync def lifespan():\n"
        "    asyncio.create_task(loop(), name='nightly')\n",
        encoding="utf-8",
    )

    data = structure(tmp_path)

    paths = {e["path"] for e in data["api_endpoints"]}
    assert "/real" in paths and "/api/x" not in paths
    assert "Base" not in {m["name"] for m in data["data_models"]}
    assert "ui-root" not in {e["kind"] for e in data["entry_points"]}
    assert {"asyncio-task"} <= {j["kind"] for j in data["background_jobs"]}


def test_fifos_dot_files_and_outside_links_are_not_read(
    tmp_path: Path, dir_link: Callable[[Path, Path], None]
) -> None:
    import os

    make_monorepo(tmp_path)
    if hasattr(os, "mkfifo"):
        os.mkfifo(tmp_path / "server/app/pipe.py")
    (tmp_path / "server/app/.hidden.py").write_text("x = 1\n", encoding="utf-8")
    outside = tmp_path.parent / f"{tmp_path.name}-secrets"
    outside.mkdir()
    (outside / "leak.py").write_text("secret = 1\n", encoding="utf-8")
    dir_link(outside, tmp_path / "server/app/linked")
    with contextlib.suppress(OSError):  # a file link needs a privilege on Windows
        (tmp_path / "server/app/leak.py").symlink_to(outside / "leak.py")

    data = structure(tmp_path)

    files = {r["file"] for p in data["packages"] for r in p["representatives"]}
    assert not any(f.endswith(("pipe.py", ".hidden.py", "leak.py")) for f in files)
    assert data["files"] == 28


def test_requirements_txt_comes_before_the_dev_file(tmp_path: Path) -> None:
    make_monorepo(tmp_path)
    (tmp_path / "server/requirements-dev.txt").write_text("pytest\n" * 1, encoding="utf-8")

    deps = next(p["dependencies"] for p in structure(tmp_path)["projects"] if p["path"] == "server")

    assert deps.index("fastapi") < deps.index("pytest")


def test_representatives_are_the_business_files_not_tiny_helpers(tmp_path: Path) -> None:
    make_monorepo(tmp_path)
    svc = tmp_path / "server/app/services"
    (svc / "error.py").write_text("class E(Exception):\n    pass\n", encoding="utf-8")
    big = "\n".join(f"def f{i}():\n    return {i}" for i in range(120))
    (svc / "billing.py").write_text(
        "from app.models import Order\nfrom app.services import orders\n" + big, encoding="utf-8"
    )
    for index in range(8):  # everyone imports the tiny helper
        (svc / f"user{index}.py").write_text("from app.services import error\n", encoding="utf-8")

    reps = packages(structure(tmp_path))["server/app/services"]["representatives"]

    names = [r["file"].rsplit("/", 1)[1] for r in reps]
    assert names[0] == "billing.py" and "error.py" not in names[:5]
    outline = next(r["outline"] for r in reps if r["file"].endswith("billing.py"))
    assert outline[0].startswith("L3 def f0") and len(outline) > 20


def test_each_sub_project_gets_its_own_install_and_test_commands(tmp_path: Path) -> None:
    make_monorepo(tmp_path)
    (tmp_path / "server/pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "client/package.json").write_text(
        '{"name": "client", "scripts": {"dev": "vite", "test": "vitest"}}', encoding="utf-8"
    )
    doc = tmp_path / "doc.md"

    subprocess.run(
        [sys.executable, str(SCRIPT), "write", str(doc), str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
    )

    run = doc.read_text(encoding="utf-8").split("<!-- gen:run -->")[1].split("<!-- /gen:run -->")[0]
    assert "`cd server && pip install -r requirements.txt`" in run
    assert "`cd server && pytest`" in run
    assert "`cd client && npm run test`" in run and "algılanamadı" not in run


def facts(root: Path) -> str:
    out = subprocess.run(
        [sys.executable, str(SCRIPT), "facts", str(root)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=20,
    )
    return out.stdout


def test_prisma_links_outside_and_fifos_do_not_enter_the_structure(tmp_path: Path) -> None:
    import os

    if not hasattr(os, "mkfifo"):
        pytest.skip("needs POSIX mkfifo")
    make_monorepo(tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}-secret.prisma"
    outside.write_text("model SecretModel {\n  id Int @id\n}\n", encoding="utf-8")
    (tmp_path / "server/schema.prisma").symlink_to(outside)
    os.mkfifo(tmp_path / "server/pipe.prisma")

    data = structure(tmp_path)

    assert "SecretModel" not in {m["name"] for m in data["data_models"]}


def test_report_project_name_never_reads_a_pyproject_symlink_outside_the_root(
    tmp_path: Path, symlink: Callable[[str | Path, Path], None]
) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-secret.toml"
    outside.write_text('[project]\nname = "SECRET-PROJECT"\n', encoding="utf-8")
    symlink(outside, tmp_path / "pyproject.toml")
    doc = tmp_path / "doc.md"
    doc.write_text("# Rapor\n", encoding="utf-8")
    out = tmp_path / "report.html"
    subprocess.run(
        [sys.executable, str(SCRIPT), "render", str(doc), str(out)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=20,
    )

    page = out.read_text(encoding="utf-8")
    assert "SECRET-PROJECT" not in page
    assert tmp_path.name in page


def test_archdoc_collect_skips_outside_symlinks_and_fifos(tmp_path: Path) -> None:
    import os

    if not hasattr(os, "mkfifo"):
        pytest.skip("needs POSIX mkfifo")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg/__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg/good.py").write_text("def ok():\n    return 1\n", encoding="utf-8")
    outside = tmp_path.parent / f"{tmp_path.name}-secret.py"
    outside.write_text("def secret():\n    return 2\n", encoding="utf-8")
    (tmp_path / "pkg/leak.py").symlink_to(outside)
    os.mkfifo(tmp_path / "pkg/pipe.py")

    output = facts(tmp_path)

    assert "pkg.good" in output
    assert "pkg.leak" not in output and "pkg.pipe" not in output
