"""Startup stays light: heavy SDKs load when a client is built, not when the CLI imports."""

import subprocess
import sys


def test_importing_the_cli_does_not_load_provider_sdks() -> None:
    code = (
        "import sys, openhood.cli.app;"
        "print([m for m in ('anthropic', 'openai') if m in sys.modules])"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)

    assert out.stdout.strip() == "[]"


def test_python_dash_m_openhood_runs_the_cli() -> None:
    out = subprocess.run(
        [sys.executable, "-m", "openhood", "--help"],
        capture_output=True,
        encoding="utf-8",  # the CLI writes UTF-8 whatever the console code page is
        check=True,
    )

    assert "Kullanım" in out.stdout


def test_the_screen_text_module_pulls_in_no_planning_code() -> None:
    code = (
        "import sys, openhood.cli.copy;"
        "heavy = ('openhood.core.roles', 'openhood.core.advisor', 'openhood.core.budget_store',"
        " 'openhood.llm.providers', 'openhood.llm.catalog', 'openhood.cli.app');"
        "print([m for m in heavy if m in sys.modules],"
        " len([m for m in sys.modules if m.startswith('openhood')]))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)

    heavy, count = out.stdout.strip().rsplit(" ", 1)
    assert heavy == "[]"
    assert int(count) <= 34  # + design_sections, design_jobs (pure text and dataclasses)
