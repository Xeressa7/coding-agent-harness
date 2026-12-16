"""`archdoc.py structure`: modelless packages, import graph, entries, endpoints, models, jobs."""

import json
import subprocess
import sys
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
    assert entries["client/src/main.tsx"] == "ui-root"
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
