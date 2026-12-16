"""`archdoc.py type`: project type detection from file evidence (design_guide S0)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from openhood.tools import skill

SCRIPT = (
    Path(skill.__file__).resolve().parent.parent / "skills/architecture-docs/scripts/archdoc.py"
)


def detect(root: Path) -> dict[str, object]:
    out = subprocess.run(
        [sys.executable, str(SCRIPT), "type", str(root)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(out.stdout)


def make(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


CASES: list[tuple[str, dict[str, str], str, list[str]]] = [
    (
        "game wins over data deps",
        {"requirements.txt": "numpy\nscipy\n", "world_work/level.dat": "x", "tool.py": ""},
        "game-tooling",
        [],
    ),
    (
        "device wins over cli",
        {
            "pyproject.toml": '[project.scripts]\nist = "a:main"\ndependencies = ["pyscard"]\n',
            "kurulum/ist.service": "[Unit]\n",
        },
        "device-agent",
        ["cli"],
    ),
    (
        "service plus frontend is full-stack",
        {
            "backend/pom.xml": "<artifactId>spring-boot-starter</artifactId>",
            "web/package.json": '{"dependencies": {"react": "1"}}',
        },
        "full-stack",
        [],
    ),
    ("service", {"requirements.txt": "fastapi\nuvicorn\n"}, "web-service", []),
    ("frontend", {"package.json": '{"devDependencies": {"vue": "3"}}'}, "web-frontend", []),
    ("data", {"requirements.txt": "pandas==2\n"}, "data-ml", []),
    ("cli", {"package.json": '{"bin": {"x": "x.js"}}'}, "cli-tool", []),
    ("library", {"pyproject.toml": "[project]\nname='x'\n"}, "library", []),
    ("unknown", {"notes.txt": "hi"}, "unknown", []),
]


@pytest.mark.parametrize(("label", "files", "expected", "secondary"), CASES)
def test_type_detection(
    tmp_path: Path, label: str, files: dict[str, str], expected: str, secondary: list[str]
) -> None:
    found = detect(make(tmp_path, files))

    assert found["type"] == expected, label
    assert found["secondary"] == secondary, label


def test_game_secondary_lists_the_other_signals(tmp_path: Path) -> None:
    found = detect(make(tmp_path, {"level.dat": "x", "requirements.txt": "pygame\npandas\n"}))

    assert found["type"] == "game-tooling" and found["secondary"] == ["data"]
    assert any(str(s).startswith("game:") for s in found["signals"])  # type: ignore[attr-defined]


def test_a_monorepo_with_manifests_three_folders_down_is_found(tmp_path: Path) -> None:
    found = detect(
        make(
            tmp_path,
            {
                "yapit-server/backend/requirements.txt": "fastapi\nsqlalchemy\n",
                "yapit-client/frontend/package.json": '{"dependencies": {"react": "1"}}',
                "wt/copy/pandas-tool/requirements.txt": "pandas\n",  # worktrees are not the project
                "node_modules/x/y/z/package.json": '{"dependencies": {"vue": "3"}}',
            },
        )
    )

    assert found["type"] == "full-stack" and found["secondary"] == []
