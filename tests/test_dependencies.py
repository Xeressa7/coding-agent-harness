"""Bağımlılıklar: dosya kataloğu, kilitler, sürüm kuralları, ecosyste.ms sorgusu, `/deps`."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.commands import ChatSession
from openhood.cli.deps_view import SECTION_ROWS, deps_detail, deps_notice, deps_summary, deps_table
from openhood.core import dependency_lookup
from openhood.core.dependencies import (
    Dependency,
    compare,
    gap,
    in_range,
    is_prerelease,
    purl,
    scan,
)
from openhood.core.dependency_lookup import Advisory, Report, check, usage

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
        "current",
        "patch",
        "minor",
        "major",
        "ahead",
    ]
    assert in_range("5.1.2", ">= 5.1, < 5.2") and not in_range("5.2", ">= 5.1, < 5.2")
    assert in_range("1.0", "= 1.0") and in_range("0.9", "< 1") and not in_range("6.0.3", "< 5.4")


def test_or_ranges_are_alternatives_not_one_and_chain() -> None:
    spec = ">=1,<2 || >=3,<4"
    assert in_range("1.5", spec) and in_range("3.5", spec)
    assert not in_range("2.5", spec)


def test_empty_and_unsupported_range_alternatives_do_not_match() -> None:
    assert not in_range("0.5", ">=1 ||")
    assert in_range("2.0", ">=1 ||")
    assert not in_range("1.0", "||")
    assert not in_range("1.0", "")
    assert not in_range("2.0", "!=1.0")
    assert not in_range("1.2.3", "~1.2")
    assert in_range("1.2.3", "1.2.3")  # bare exact version still means `=`


def test_a_bad_lock_file_is_reported_without_stopping_the_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.core import dependencies as deps_module

    write(tmp_path, "requirements.txt", "httpx==0.28.1\n")
    write(tmp_path, "package.json", '{"dependencies": {"react": "19.0.0"}}')
    write(tmp_path, "package-lock.json", "[]")
    write(tmp_path, "Cargo.toml", '[dependencies]\nserde = "1"\n')
    write(tmp_path, "Cargo.lock", "garbage")

    def unreadable(path: Path) -> dict[str, str]:
        raise OSError("permission denied")

    monkeypatch.setitem(deps_module.LOCKS, "Cargo.lock", ("cargo", unreadable))

    found = scan(tmp_path)
    names = {d.name for d in found.dependencies}

    assert {"httpx", "react", "serde"} <= names
    assert any(e.startswith("package-lock.json") for e in found.errors)
    assert any(e.startswith("Cargo.lock") for e in found.errors)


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
    assert by["PyYAML"].installed == "6.0.3" and by["pytest"].group == "dev"
    assert by["pytest"].installed == "9.1" and by["pytest"].installed_from == "pinned"
    assert by["react"].installed == "19.1.0" and "local" not in by and "gizli" not in by
    assert by["vite"].installed == "7.1.0" and by["vite"].group == "dev"
    assert by["serde"].installed == "1.0.200" and "mine" not in by
    assert (
        by["golang.org/x/net"].group == "indirect"
        and by["github.com/gin-gonic/gin"].installed == "v1.9.0"
    )
    assert by["rails"].installed == "7.1.3" and "php" not in by and "laravel/framework" in by
    assert by["com.squareup.okhttp3:okhttp"].installed == "4.12.0"
    assert (
        by["junit:junit"].group == "dev" and by["com.google.code.gson:gson"].installed == "2.10.1"
    )
    assert by["com.squareup.retrofit2:retrofit"].installed == "2.9.0"
    assert by["Newtonsoft.Json"].installed == "13.0.1" and by["http"].declared == "^1.2.0"
    assert by["numpy"].ecosystem == "conda" and by["requests"].installed == "2.32.0"
    assert (
        by["python"].installed == "3.12-slim"
        and "base" not in by
        and len([d for d in found.dependencies if d.ecosystem == "docker"]) == 1
    )
    assert by["actions/checkout"].installed == "v4" and by["actions/checkout"].group == "tooling"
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
            assert "openhood-deps" in request.headers["user-agent"]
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
    assert by["pyyaml"].status == "major" and by["pyyaml"].used_in == 1
    assert [a.ids[0] for a in by["pyyaml"].advisories] == ["CVE-2019-20477"]
    assert by["pyyaml"].advisories[0].fixed == "5.2"
    assert by["httpx"].status == "current" and by["httpx"].used_in == 0
    assert by["python"].latest == "3.15.0" and by["python"].status == "minor"
    assert by["ozel-paket"].status == "not-found" and not by["ozel-paket"].found

    again, _ = await check(found, transport=httpx.MockTransport(handler))
    assert len(calls) == 2 and {r.status for r in again} == {r.status for r in reports}

    table = deps_table(reports, ["setup.py"], [], None)
    assert table.startswith(copy.deps_head(4, 1, 2, 1))
    assert table.index("`pyyaml`") < table.index("`python`") < table.index("`httpx`")
    assert "**1 açık** (kritik, 5.2 düzeltir)" in table and "setup.py" in table
    assert deps_notice(reports) == copy.deps_notice(1, 1)
    assert deps_notice(reports) == "1 bağımlılıkta güvenlik açığı, 1 büyük güncelleme · /deps"


async def test_offline_and_network_errors_never_invent_status(tmp_path: Path) -> None:
    write(tmp_path, "requirements.txt", "httpx==0.28.1\n")
    found = scan(tmp_path)

    offline, error = await check(found, offline=True)
    assert error is None and offline[0].status == "unknown" and deps_notice(offline) is None

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("yok", request=request)

    reports, error = await check(found, transport=httpx.MockTransport(broken))
    assert error is not None and "ulaşılamadı" in error and reports[0].status == "unknown"
    assert g.ALERT in deps_table(reports, [], [], error)


def deps_session(tmp_path: Path) -> ChatSession:
    from openhood.core.anatomy import get_preset
    from openhood.llm.providers import get_provider
    from openhood.llm.scripted import ScriptedLLM

    return ChatSession(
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


async def test_chat_command_shows_the_table_offline(tmp_path: Path) -> None:
    session = deps_session(tmp_path)
    empty = await session.run("/deps offline")
    write(tmp_path, "requirements.txt", "httpx==0.28.1\n")
    table = await session.run("/deps all offline")
    summary = await session.run("/deps offline")
    detail = await session.run("/deps httpx offline")
    steps: list[str] = []
    await session.run("/deps offline", on_progress=steps.append)

    assert empty.text.startswith("Bağımlılık dosyası")
    assert (
        table.view == "panel" and "`httpx`" in table.text and copy.DEPS_UNKNOWN_STATUS in table.text
    )
    assert summary.view == "panel" and "**1 bağımlılık**" in summary.text
    assert "### `httpx`" in detail.text and "0.28.1" in detail.text
    assert len(steps) == 2 and steps[1] == "Kullanım sayılıyor"  # step 1: the scan text of /deps
    assert await session.deps_notice() is None


async def test_the_folders_left_out_because_they_are_links_are_named(
    tmp_path: Path, dir_link: Callable[[Path, Path], None]
) -> None:
    root, outside = tmp_path / "project", tmp_path / "outside"
    write(outside, "package.json", '{"dependencies": {"left-pad": "1.0.0"}}')
    write(root, "packages/readme.md", "x")
    dir_link(outside, root / "packages" / "web")
    dir_link(outside, root / "node_modules")  # skipped anyway: not worth a line
    line = copy.deps_linked(["packages/web"])
    session = deps_session(root)

    assert (await session.run("/deps offline")).text == f"{copy.DEPS_NONE}\n\n{line}"
    write(root, "requirements.txt", "httpx==0.28.1\n")
    for command in ("/deps offline", "/deps all offline", "/deps left-pad offline"):
        assert (await session.run(command)).text.endswith(line)
    assert scan(root).linked == ["packages/web"]


def synthetic_reports() -> list[Report]:
    """123 reports: 8 risky, 70 major, 30 minor, 8 patch, 11 current, 3 unlocked, 1 not found."""
    shape = (
        ["major"] * 70 + ["minor"] * 30 + ["patch"] * 8 + ["current"] * 11 + ["unlocked"] * 3
    ) + ["not-found"]
    groups = ["runtime", "dev", "tooling"]
    reports: list[Report] = []
    for n, status in enumerate(shape):
        dep = Dependency(f"pkg-{n:03d}", "npm", "^1", "1.0.0", "package.json", groups[n % 3])
        report = Report(dep, f"paket {n} açıklaması", "2.0.0", status, used_in=1)
        if status == "unlocked":
            report.dependency = Dependency(dep.name, "npm", "^1", None, "package.json", "runtime")
        if status == "not-found":
            report.latest, report.found = None, False
        reports.append(report)
    for n in range(8):  # every advisory belongs to a package; the 3rd has 3 of them
        count = 3 if n == 2 else 1
        reports[n].advisories = [
            Advisory(
                f"Açık {n}.{i}", "HIGH" if i else "CRITICAL", (f"CVE-{n}-{i}",), f"1.{i}.9", "u"
            )
            for i in range(count)
        ]
    for report in reports[100:104]:  # runtime packages that nothing imports
        report.used_in = 0
        report.dependency = Dependency(report.dependency.name, "npm", "^1", "1.0.0", "p.json")
    return reports


def test_summary_is_sectioned_capped_and_grouped_per_package() -> None:
    reports = synthetic_reports()
    text = deps_summary(reports, ["x.cabal"], ["bozuk.json: ValueError"], None)

    assert text.startswith(copy.deps_head(123, 8, 108, 70))
    assert f"### {copy.deps_section_risky(8)}" in text
    assert f"### {copy.deps_section_major(70, 24)}" in text
    assert f" · {copy.DEPS_RUNTIME} " in text
    assert f"### {copy.deps_section_unused(4)}" in text
    assert (
        text.index("Güvenlik açığı (8)")
        < text.index("Büyük güncelleme")
        < text.index("Kullanılmıyor")
    )
    risky = text.split("### Büyük güncelleme")[0]
    rows = [line for line in risky.splitlines() if line.startswith("| `")]
    assert len(rows) == SECTION_ROWS and copy.deps_more(8 - SECTION_ROWS) in risky
    assert "`pkg-002`" in risky and "3 açık" in risky  # one row per package, never per advisory
    assert "kritik" in risky
    major = text.split("### Büyük güncelleme")[1].split("###")[0]
    assert copy.deps_more(70 - SECTION_ROWS) in major
    runtime_first = [line for line in major.splitlines() if line.startswith("| `")]
    assert all(
        "_" not in row.split("|")[1] for row in runtime_first
    )  # no dev/tooling before runtime
    assert copy.deps_counts(38, 11, 3, 0) in text
    assert copy.deps_missing(1, "`pkg-122`") in text
    assert "`x.cabal`" in text and "`bozuk.json`" in text and "ValueError" not in text
    assert copy.DEPS_FOOTER_SUMMARY in text
    assert "Ne işe yarar" not in text and "açıklaması" not in text
    assert len(text.splitlines()) < 70  # was 130+ rows plus a line per advisory


def test_summary_collapses_duplicates_and_stays_short_when_clean() -> None:
    one = Report(Dependency("httpx", "pypi", "", "1.0", "a.txt", "dev"), status="current")
    two = Report(Dependency("httpx", "pypi", "", "1.0", "b.txt", "runtime"), status="current")
    text = deps_summary([one, two], [], [], "ağ yok")

    assert text.startswith("**1 bağımlılık** · güvenlik açığı yok · güncelleme yok")
    assert "###" not in text and "Güncel 1" in text and f"{g.ALERT} ağ yok" in text


def test_full_table_lists_every_package_and_one_advisory_line_per_package() -> None:
    reports = synthetic_reports()
    table = deps_table(reports, [], [], None)

    assert all(f"`{r.dependency.name}`" in table for r in reports)
    lines = [line for line in table.splitlines() if line.startswith("- `")]
    assert len(lines) == 8  # 12 advisories, one line per package
    triple = next(line for line in lines if "`pkg-002`" in line)
    assert "+2 açık daha" in triple and "`/deps pkg-002`" in triple and "kritik" not in triple


def test_detail_shows_one_package_with_every_advisory_or_close_names() -> None:
    reports = synthetic_reports()
    detail = deps_detail(reports, "PKG-002")

    assert detail.startswith("### `pkg-002` · npm") and "paket 2 açıklaması" in detail
    assert "**Son sürüm:** 2.0.0" in detail and "kurulu 1.0.0" in detail
    assert detail.count("- **") == 3 and "CVE-2-0" in detail and "CVE-2-2" in detail
    assert "Güvenlik açıkları (3)" in detail
    missing = deps_detail(reports, "pkg-0022")
    assert "bulunamadı" in missing and "Yakın adlar" in missing and "`pkg-002`" in missing
    assert "Yakın adlar" not in deps_detail(reports, "zzzz")


def lookup_handler(calls: list[int]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        purls = json.loads(request.content)["purls"]
        calls.append(len(purls))
        return httpx.Response(200, json=[package(p, "2.0.0") for p in purls])

    return handler


async def test_check_reports_each_step_and_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, "requirements.txt", "\n".join(f"pkg{n}==1.0" for n in range(5)))
    monkeypatch.setattr(dependency_lookup, "BATCH", 2)
    steps: list[str] = []
    calls: list[int] = []

    await check(
        scan(tmp_path),
        transport=httpx.MockTransport(lookup_handler(calls)),
        on_progress=steps.append,
    )
    assert sorted(calls) == [1, 2, 2]
    assert steps == [
        "ecosyste.ms soruluyor · 0/3 parti",
        "ecosyste.ms soruluyor · 1/3 parti",
        "ecosyste.ms soruluyor · 2/3 parti",
        "ecosyste.ms soruluyor · 3/3 parti",
        "Kullanım sayılıyor",
    ]

    quiet: list[str] = []  # cached and offline runs never mention the network
    await check(scan(tmp_path), on_progress=quiet.append)
    assert quiet == ["Kullanım sayılıyor"]


async def test_concurrent_batches_match_sequential_results_and_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, "requirements.txt", "\n".join(f"pkg{n}==1.0" for n in range(7)))
    monkeypatch.setattr(dependency_lookup, "BATCH", 2)
    found = scan(tmp_path)
    outcomes: list[tuple[list[tuple[str, str, str | None]], set[str]]] = []
    for limit in (1, 4):
        monkeypatch.setattr(dependency_lookup, "CONCURRENCY", limit)
        cache = tmp_path / f"cache-{limit}.json"
        reports, error = await check(
            found, cache_path=cache, transport=httpx.MockTransport(lookup_handler([]))
        )
        assert error is None
        outcomes.append(
            (
                sorted((r.dependency.name, r.status, r.latest) for r in reports),
                set(json.loads(cache.read_text(encoding="utf-8"))),
            )
        )
    assert outcomes[0] == outcomes[1] and len(outcomes[1][1]) == 7


async def test_a_failed_batch_keeps_the_others_cached_and_reports_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, "requirements.txt", "\n".join(f"pkg{n}==1.0" for n in range(4)))
    monkeypatch.setattr(dependency_lookup, "BATCH", 2)
    monkeypatch.setattr(dependency_lookup, "CONCURRENCY", 1)
    seen = 0

    def flaky(request: httpx.Request) -> httpx.Response:
        nonlocal seen
        seen += 1
        if seen == 2:
            raise httpx.ConnectError("yok", request=request)
        return lookup_handler([])(request)

    cache = tmp_path / "cache.json"
    reports, error = await check(
        scan(tmp_path), cache_path=cache, transport=httpx.MockTransport(flaky)
    )

    assert error is not None and "ulaşılamadı" in error
    assert sorted(r.status for r in reports) == ["major", "major", "unknown", "unknown"]
    assert len(json.loads(cache.read_text(encoding="utf-8"))) == 2
