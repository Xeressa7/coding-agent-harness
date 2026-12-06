"""One-line chat rows for tool calls and the read-only exploration test."""

import json
from pathlib import Path

import pytest

from openhood.cli.tool_rows import (
    action_text,
    exploration_kind,
    group_title,
    relativize,
    row_text,
)
from openhood.core.events import ToolFinished
from openhood.messages import ToolCall, ToolResult

ROOT = Path("/work/proj")


def bash(command: str, **extra: object) -> ToolCall:
    return ToolCall(id="c", name="bash", arguments=json.dumps({"command": command, **extra}))


def finished(
    call: ToolCall,
    *,
    outcome: str = "",
    content: str = "",
    is_error: bool = False,
    exit_code: int | None = None,
    summary: str = "",
) -> ToolFinished:
    details = {} if exit_code is None else {"exit_code": exit_code}
    return ToolFinished(
        call=call,
        result=ToolResult(tool_call_id="c", content=content, is_error=is_error),
        outcome=outcome,
        summary=summary,
        details=details,
    )


def test_bash_row_drops_cd_and_root_and_the_zero_exit_text() -> None:
    call = bash('cd /work/proj/app && grep -rn "Path(" /work/proj/app/api/')
    event = finished(call, outcome="çıkış kodu 0 · 17 satır çıktı", exit_code=0)
    assert row_text(event, ROOT) == '✓ grep -rn "Path(" app/api/ · 17 satır çıktı'


def test_nonzero_exit_gets_a_warning_glyph_and_keeps_the_code() -> None:
    event = finished(bash("false"), outcome="çıkış kodu 1 · 5 satır çıktı", exit_code=1)
    assert row_text(event, ROOT) == "! false · çıkış kodu 1 · 5 satır çıktı"


def test_failed_call_shows_the_first_line_of_the_reason() -> None:
    call = bash("sleep 99")
    event = finished(call, outcome="Komut 60 sn içinde bitmedi, durduruldu.", is_error=True)
    assert row_text(event, ROOT) == "✗ sleep 99 · Komut 60 sn içinde bitmedi, durduruldu."
    # No outcome: the first line of the result content, with the project path made relative.
    event = finished(call, content="/work/proj/x.py: yok\nikinci satır", is_error=True)
    assert row_text(event, ROOT) == "✗ sleep 99 · x.py: yok"
    refused = finished(call, outcome="izin verilmedi", is_error=True)
    assert row_text(refused, ROOT) == "✗ sleep 99 · izin verilmedi"


def test_file_tool_rows_show_the_relative_path_and_range() -> None:
    call = ToolCall(id="c", name="read_file", arguments="{}")
    event = finished(call, outcome="40 satır", summary="/work/proj/a/b.py · satır 1–40")
    assert row_text(event, ROOT) == "✓ read_file a/b.py · satır 1–40 · 40 satır"
    assert row_text(event, ROOT, with_action=False) == "✓ read_file · 40 satır"


def test_long_command_is_cut_with_an_ellipsis_and_background_is_marked() -> None:
    text = action_text(bash("echo " + "x" * 200), "", ROOT)
    assert len(text) <= 48 and text.endswith("…")
    assert action_text(bash("npm run dev", background=True), "", ROOT) == "& npm run dev"
    assert action_text(bash("cat > f.py <<'PY'\nx = 1\nPY"), "", ROOT) == "cat > f.py <<'PY' …"
    # Without usable arguments the describe() text is used: cwd prefix and `$` are dropped.
    broken = ToolCall(id="c", name="bash", arguments="{")
    assert action_text(broken, "app/ $ cd /work/proj/app && ls", ROOT) == "ls"


def test_paths_outside_the_root_never_show_the_home_directory() -> None:
    home = Path.home().as_posix()
    assert relativize(f"{home}/other/x.py", ROOT) == "~/other/x.py"
    assert relativize("/work/proj-server/x", ROOT) == "/work/proj-server/x"
    assert relativize("cd /work/proj && ls", ROOT) == "cd . && ls"


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        ("grep -rn foo app/", "arama"),
        ('cd app && rg "x" | head -5', "arama"),
        ("ls -la", "listeleme"),
        ("cat a.py", "okuma"),
        ("sed -n '1,40p' a.py", "okuma"),
        ("git log --oneline -5", "okuma"),
        ("git diff && git status", "okuma"),
        ("cd x && ls && echo ---", "listeleme"),
        ("wc -l a.py 2>&1", "okuma"),
        ("sed -i s/a/b/ a.py", None),
        ("git commit -m x", None),
        ("find . -name '*.pyc' -delete", None),
        ("cat a > b", None),
        ("cat <<EOF\nx\nEOF", None),
        ("ls && rm -rf build", None),
        ("pytest -q", None),
        ("cd app", None),
        ("echo $(rm x)", None),
        ('echo "$(rm x)"', None),
        ("sort -o out.txt in.txt", None),
        ("tee out.txt", None),
        ("git branch -D x", None),
        ("git branch", "okuma"),
        ("git branch --show-current", "okuma"),
        ("git ls-files | head -3", "listeleme"),
        ("git grep -n foo", "arama"),
        ("git blame a.py && git rev-parse HEAD", "okuma"),
        ('sed -n \'1,80p\' x.py && echo "===" && grep -n "a\\|b" y.py', "okuma"),
        ('ls tests/ | grep -i "a\\|b"; echo "---"', "listeleme"),
        ('grep -rn "->" app/ | sort | uniq -c', "arama"),
        ("which python; pwd; stat a.py; du -sh .", "okuma"),
        ("jq . a.json | column -t", "okuma"),
        ("printf x", None),
    ],
)
def test_exploration_is_read_only_commands_only(command: str, kind: str | None) -> None:
    assert exploration_kind(bash(command)) == kind


def test_file_tools_classify_by_name() -> None:
    def kind(name: str) -> str | None:
        return exploration_kind(ToolCall(id="c", name=name, arguments="{}"))

    assert [kind(n) for n in ("read_file", "search", "list_dir", "write_file", "edit_file")] == [
        "okuma",
        "arama",
        "listeleme",
        None,
        None,
    ]


def test_group_title_counts_kinds_errors_and_time() -> None:
    assert group_title({"okuma": 9, "arama": 6}, 0, "41 sn") == "Keşif · 9 okuma, 6 arama · 41 sn"
    assert group_title({"listeleme": 1}, 2, "1.0 sn") == "Keşif · 1 listeleme · 2 hata · 1.0 sn"


def test_plan_row_does_not_repeat_its_summary() -> None:
    call = ToolCall(id="c", name="update_plan", arguments="{}")
    event = finished(call, outcome="1/3 tamam · şimdi: Düzelt", summary="1/3 adım tamam")
    event = event.model_copy(update={"category": "plan"})
    assert row_text(event, ROOT) == "✓ update_plan · 1/3 tamam · şimdi: Düzelt"


def test_plain_stream_line_uses_the_same_glyph_and_reason_rules() -> None:
    from openhood.cli.render import live_outcome

    call = bash("make")
    bad_exit = finished(call, outcome="çıkış kodu 2 · 3 satır çıktı", exit_code=2)
    assert live_outcome(bad_exit) == "! bash · çıkış kodu 2 · 3 satır çıktı"
    ok = finished(call, outcome="çıkış kodu 0 · 3 satır çıktı", exit_code=0)
    assert live_outcome(ok) == "✓ bash · 3 satır çıktı"
    failed = finished(call, content="/work/proj/a.py: yok", is_error=True)
    assert live_outcome(failed, ROOT) == "✗ bash · a.py: yok"


def test_error_summary_relativizes_paths_and_limits_size() -> None:
    from openhood.cli.tool_rows import error_summary

    assert error_summary("yok: /work/proj/src/a.py", ROOT) == "yok: src/a.py"
    assert "bilinmeyen" in error_summary(None, ROOT).lower()
    long = "\n".join(f"satır {i}" for i in range(20))
    shown = error_summary(long, ROOT)
    assert shown.count("\n") < 6 and shown.endswith("…")
    assert len(error_summary("x" * 2000, ROOT)) <= 501
