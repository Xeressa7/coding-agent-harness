"""Bağımlılıklar: dosya kataloğu, kilitler, sürüm kuralları, ecosyste.ms sorgusu, `/deps`."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from harness.cli.deps_view import deps_notice, deps_table
from harness.core.dependencies import compare, gap, in_range, is_prerelease, purl, scan
from harness.core.dependency_lookup import check, usage

pytestmark = pytest.mark.anyio


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_version_rules() -> None:
    assert compare("1.10.0", "1.9.9") == 1 and compare("v2.0", "2.0.0") == 0
    assert compare("1.0rc1", "1.0") == -1 and compare("1.0", "1.0.post1") == -1
    assert (
        is_prerelease("3.16.0a2")
        and is_prerelease("2.0.0-beta.1")
        and is_prerelease("1.0-SNAPSHOT")
    )
    assert not is_prerelease("2023.08.00") and not is_prerelease("v7.0.1")
    assert [gap("1.2.3", v) for v in ("1.2.3", "1.2.4", "1.3.0", "2.0.0", "1.0")] == [
        "güncel",
        "yama",
        "küçük",
        "büyük",
        "ileride",
    ]
    assert in_range("5.1.2", ">= 5.1, < 5.2") and not in_range("5.2", ">= 5.1, < 5.2")
    assert in_range("1.0", "= 1.0") and in_range("0.9", "< 1") and not in_range("6.0.3", "< 5.4")


def test_purls_follow_each_ecosystem() -> None:
    assert purl("pypi", "PyYAML") == "pkg:pypi/pyyaml"
    assert purl("pypi", "Zope.Interface") == "pkg:pypi/zope-interface"
    assert purl("npm", "@types/node") == "pkg:npm/%40types/node"
    assert purl("maven", "com.squareup:okhttp") == "pkg:maven/com.squareup/okhttp"
    assert purl("docker", "python") == "pkg:docker/library/python"
    assert purl("golang", "github.com/gin-gonic/gin") == "pkg:golang/github.com/gin-gonic/gin"


def test_scan_reads_many_ecosystems_and_their_locks(tmp_path: Path) -> None:
    write(
        tmp_path,
        "pyproject.toml",
        '[project]\ndependencies = ["httpx>=0.28", "PyYAML"]\n'
        '[dependency-groups]\ndev = ["pytest==9.1"]\n',
    )
    write(
        tmp_path,
        "uv.lock",
        '[[package]]\nname = "httpx"\nversion = "0.28.1"\n'
        '[[package]]\nname = "pyyaml"\nversion = "6.0.3"\n',
    )
    write(
        tmp_path,
        "web/package.json",
        json.dumps(
            {
                "dependencies": {"react": "^19.0.0", "local": "file:../x"},
                "devDependencies": {"vite": "7.1.0"},
            }
        ),
    )
    write(
        tmp_path,
        "web/package-lock.json",
        json.dumps(
            {
                "packages": {
                    "": {},
                    "node_modules/react": {"version": "19.1.0"},
                    "node_modules/a/node_modules/react": {"version": "1.0.0"},
                }
            }
        ),
    )
    write(tmp_path, "web/node_modules/x/package.json", '{"dependencies": {"gizli": "1"}}')
    write(
        tmp_path,
        "svc/Cargo.toml",
        '[dependencies]\nserde = { version = "1", features = ["d"] }\n'
        'mine = { path = "../mine" }\n',
    )
    write(tmp_path, "svc/Cargo.lock", '[[package]]\nname = "serde"\nversion = "1.0.200"\n')
    write(
        tmp_path,
        "go.mod",
        "module x\n\nrequire (\n\tgithub.com/gin-gonic/gin v1.9.0\n"
        "\tgolang.org/x/net v0.1.0 // indirect\n)\n",
    )
    write(tmp_path, "Gemfile", "gem 'rails', '~> 7.1'\n")
    write(tmp_path, "Gemfile.lock", "GEM\n  specs:\n    rails (7.1.3)\n")
    write(tmp_path, "composer.json", '{"require": {"php": ">=8", "laravel/framework": "^11.0"}}')
    write(
        tmp_path,
        "pom.xml",
        '<project xmlns="http://maven.apache.org/POM/4.0.0"><properties>'
        "<ok.v>4.12.0</ok.v></properties><dependencies><dependency><groupId>com.squareup.okhttp3"
        "</groupId><artifactId>okhttp</artifactId><version>${ok.v}</version></dependency>"
        "</dependencies></project>",
    )
    write(
        tmp_path,
        "app/build.gradle.kts",
        'dependencies {\n  implementation("com.google.code.gson:'
        'gson:2.10.1")\n  testImplementation("junit:junit:4.13.2")\n}\n',
    )
    write(
        tmp_path,
        "gradle/libs.versions.toml",
        '[versions]\nretro = "2.9.0"\n[libraries]\n'
        'retrofit = { module = "com.squareup.retrofit2:retrofit", version.ref = "retro" }\n',
    )
    write(
        tmp_path,
        "App/App.csproj",
        '<Project><ItemGroup><PackageReference Include="Newtonsoft.Json"'
        ' Version="13.0.1" /></ItemGroup></Project>',
    )
    write(
        tmp_path,
        "mobile/pubspec.yaml",
        "dependencies:\n  flutter:\n    sdk: flutter\n  http: ^1.2.0\n",
    )
    write(
        tmp_path,
        "environment.yml",
        "dependencies:\n  - numpy=1.26\n  - pip:\n    - requests==2.32.0\n",
    )
    write(tmp_path, "Dockerfile", "FROM python:3.12-slim AS base\nFROM ghcr.io/x/y:1\nFROM base\n")
    write(tmp_path, ".github/workflows/ci.yml", "steps:\n  - uses: actions/checkout@v4\n")
    write(tmp_path, "setup.py", "from setuptools import setup\n")
    write(tmp_path, "bozuk/package.json", "{bozuk")

    found = scan(tmp_path)
    by = {d.name: d for d in found.dependencies}

    assert (by["httpx"].installed, by["httpx"].installed_from) == ("0.28.1", "uv.lock")
    assert by["PyYAML"].installed == "6.0.3" and by["pytest"].group == "geliştirme"
    assert by["pytest"].installed == "9.1" and by["pytest"].installed_from == "sabit"
    assert by["react"].installed == "19.1.0" and "local" not in by and "gizli" not in by
    assert by["vite"].installed == "7.1.0" and by["vite"].group == "geliştirme"
    assert by["serde"].installed == "1.0.200" and "mine" not in by
    assert (
        by["golang.org/x/net"].group == "dolaylı"
        and by["github.com/gin-gonic/gin"].installed == "v1.9.0"
    )
    assert by["rails"].installed == "7.1.3" and "php" not in by and "laravel/framework" in by
    assert by["com.squareup.okhttp3:okhttp"].installed == "4.12.0"
    assert (
        by["junit:junit"].group == "geliştirme"
        and by["com.google.code.gson:gson"].installed == "2.10.1"
    )
    assert by["com.squareup.retrofit2:retrofit"].installed == "2.9.0"
    assert by["Newtonsoft.Json"].installed == "13.0.1" and by["http"].declared == "^1.2.0"
    assert by["numpy"].ecosystem == "conda" and by["requests"].installed == "2.32.0"
    assert (
        by["python"].installed == "3.12-slim"
        and "base" not in by
        and len([d for d in found.dependencies if d.ecosystem == "docker"]) == 1
    )
    assert by["actions/checkout"].installed == "v4" and by["actions/checkout"].group == "araç"
    assert found.unparsed == ["setup.py"]
    assert len(found.errors) == 1 and found.errors[0].startswith("bozuk/package.json")


def test_usage_counts_imports_with_known_names(tmp_path: Path) -> None:
    write(tmp_path, "requirements.txt", "PyYAML==6.0\nrequests==2.0\nrich==1\n")
    write(tmp_path, "app/a.py", "import yaml\nfrom rich.console import Console\n")
    write(tmp_path, "app/b.py", "import yaml\n")
    write(tmp_path, "package.json", '{"dependencies": {"@scope/ui": "1.0.0", "left-pad": "1.0.0"}}')
    write(
        tmp_path, "src/x.ts", "import { B } from '@scope/ui/button'\nconst r = require('./yerel')\n"
    )

    counts = usage(scan(tmp_path))

    assert counts["pkg:pypi/pyyaml"] == 2 and counts["pkg:pypi/rich"] == 1
    assert counts["pkg:pypi/requests"] == 0
    assert counts["pkg:npm/%40scope/ui"] == 1 and counts["pkg:npm/left-pad"] == 0


def package(name: str, latest: str, **extra: Any) -> dict[str, Any]:
    return {
        "purl": name,
        "name": name,
        "description": f"{name} açıklaması",
        "latest_release_number": latest,
        "status": None,
        "advisories": [],
        **extra,
    }


async def test_check_reports_updates_advisories_and_uses_cache(
    tmp_path: Path, packages_cache: Path
) -> None:
    write(tmp_path, "requirements.txt", "pyyaml==5.1.1\nhttpx==0.28.1\nozel-paket==1.0\n")
    write(tmp_path, "Dockerfile", "FROM python:3.12\n")
    write(tmp_path, "a.py", "import yaml\n")
    advisory = {
        "title": "Deserialization",
        "severity": "CRITICAL",
        "identifiers": ["CVE-2019-20477"],
        "url": "https://example.test/a",
        "withdrawn_at": None,
        "packages": [
            {
                "purl": "pkg:pypi/pyyaml",
                "versions": [
                    {"vulnerable_version_range": ">= 5.1, < 5.2", "first_patched_version": "5.2"}
                ],
            }
        ],
    }
    old = {
        **advisory,
        "packages": [
            {
                "purl": "pkg:pypi/pyyaml",
                "versions": [{"vulnerable_version_range": "< 4", "first_patched_version": "4"}],
            }
        ],
    }
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("bulk_lookup"):
            assert "harness-deps" in request.headers["user-agent"]
            return httpx.Response(
                200,
                json=[
                    package("pkg:pypi/pyyaml", "6.0.3", advisories=[advisory, old]),
                    package("pkg:pypi/httpx", "0.28.1"),
                    package(
                        "pkg:docker/library/python",
                        "3.16.0a2",
                        version_numbers_url="https://packages.ecosyste.ms/v/python",
                    ),
                ],
            )
        return httpx.Response(200, json=["3.16.0a2", "3.14.1", "3.15.0", "3.15.0rc1"])

    found = scan(tmp_path)
    reports, error = await check(found, transport=httpx.MockTransport(handler))
    by = {r.dependency.name: r for r in reports}

    assert error is None and calls == ["/api/v1/packages/bulk_lookup", "/v/python"]
    assert by["pyyaml"].status == "büyük" and by["pyyaml"].used_in == 1
    assert [a.ids[0] for a in by["pyyaml"].advisories] == ["CVE-2019-20477"]
    assert by["pyyaml"].advisories[0].fixed == "5.2"
    assert by["httpx"].status == "güncel" and by["httpx"].used_in == 0
    assert by["python"].latest == "3.15.0" and by["python"].status == "küçük"
    assert by["ozel-paket"].status == "katalogda yok" and not by["ozel-paket"].found

    again, _ = await check(found, transport=httpx.MockTransport(handler))
    assert len(calls) == 2 and {r.status for r in again} == {r.status for r in reports}

    table = deps_table(reports, ["setup.py"], [], None)
    assert table.startswith("**4 bağımlılık** · 1 güvenlik açığı · 2 güncelleme (1 büyük)")
    assert table.index("`pyyaml`") < table.index("`python`") < table.index("`httpx`")
    assert "**1 açık** (critical, 5.2 düzeltir)" in table and "setup.py" in table
    assert (
        deps_notice(reports)
        == "1 bağımlılıkta güvenlik açığı · 1 büyük güncelleme · ayrıntı: /deps"
    )


async def test_offline_and_network_errors_never_invent_status(tmp_path: Path) -> None:
    write(tmp_path, "requirements.txt", "httpx==0.28.1\n")
    found = scan(tmp_path)

    offline, error = await check(found, offline=True)
    assert error is None and offline[0].status == "bilinmiyor" and deps_notice(offline) is None

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("yok", request=request)

    reports, error = await check(found, transport=httpx.MockTransport(broken))
    assert error is not None and "ulaşılamadı" in error and reports[0].status == "bilinmiyor"
    assert "⚠" in deps_table(reports, [], [], error)


async def test_chat_command_shows_the_table_offline(tmp_path: Path) -> None:
    from harness.cli.commands import ChatSession
    from harness.core.anatomy import get_preset
    from harness.llm.providers import get_provider
    from harness.llm.scripted import ScriptedLLM

    session = ChatSession(
        root=tmp_path,
        anatomy=get_preset("bash"),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=lambda provider, model, effort: ScriptedLLM([]),
        load_models=lambda provider: None,  # type: ignore[arg-type,return-value]
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=tmp_path / "logs",
    )
    empty = await session.run("/deps çevrimdışı")
    write(tmp_path, "requirements.txt", "httpx==0.28.1\n")
    table = await session.run("/deps çevrimdışı")

    assert empty.text.startswith("Bağımlılık dosyası bulunamadı")
    assert table.view == "panel" and "`httpx`" in table.text and "sorulamadı" in table.text
    assert await session.deps_notice() is None
