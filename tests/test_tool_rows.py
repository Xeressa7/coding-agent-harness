"""One-line chat rows for tool calls and the read-only exploration test."""

import json
import os
from pathlib import Path

import pytest

from openhood.cli import copy
from openhood.cli import glyphs as g
from openhood.cli.tool_rows import (
    action_text,
    exploration_kind,
    finished_view,
    group_title,
    relativize,
    row_text,
    running_view,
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
    assert row_text(event, ROOT) == '✓ Çalıştırdı grep -rn "Path(" app/api/ · 17 satır çıktı'


def test_nonzero_exit_gets_a_warning_glyph_and_keeps_the_code() -> None:
    event = finished(bash("false"), outcome="çıkış kodu 1 · 5 satır çıktı", exit_code=1)
    assert row_text(event, ROOT) == "! Çalıştırdı false · çıkış 1"


def test_failed_call_shows_the_first_line_of_the_reason() -> None:
    call = bash("sleep 99")
    event = finished(call, outcome="Komut 60 sn içinde bitmedi, durduruldu.", is_error=True)
    assert (
        row_text(event, ROOT)
        == "✗ Çalıştıramadı sleep 99 · Komut 60 sn içinde bitmedi, durduruldu."
    )
    # No outcome: the first line of the result content, with the project path made relative.
    event = finished(call, content="/work/proj/x.py: yok\nikinci satır", is_error=True)
    assert row_text(event, ROOT) == "✗ Çalıştıramadı sleep 99 · x.py: yok"
    refused = finished(call, outcome="izin verilmedi", is_error=True)
    assert row_text(refused, ROOT) == "✗ Çalıştıramadı sleep 99 · Reddedildi"


def test_file_tool_rows_show_the_relative_path_and_range() -> None:
    call = ToolCall(id="c", name="read_file", arguments="{}")
    event = finished(call, outcome="40 satır", summary="/work/proj/a/b.py · satır 1–40")
    assert row_text(event, ROOT) == "✓ Okudu a/b.py · satır 1–40 · 40 satır"
    assert row_text(event, ROOT, with_action=False) == "✓ Okudu · 40 satır"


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
        ("grep -rn foo app/", "search"),
        ('cd app && rg "x" | head -5', "search"),
        ("ls -la", "list"),
        ("cat a.py", "read"),
        ("sed -n '1,40p' a.py", "read"),
        ("git log --oneline -5", "read"),
        ("git diff && git status", "read"),
        ("cd x && ls && echo ---", "list"),
        ("wc -l a.py 2>&1", "read"),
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
        ("git branch", "read"),
        ("git branch --show-current", "read"),
        ("git ls-files | head -3", "list"),
        ("git grep -n foo", "search"),
        ("git blame a.py && git rev-parse HEAD", "read"),
        ('sed -n \'1,80p\' x.py && echo "===" && grep -n "a\\|b" y.py', "read"),
        ('ls tests/ | grep -i "a\\|b"; echo "---"', "list"),
        ('grep -rn "->" app/ | sort | uniq -c', "search"),
        ("which python; pwd; stat a.py; du -sh .", "read"),
        ("jq . a.json | column -t", "read"),
        ("printf x", None),
    ],
)
def test_exploration_is_read_only_commands_only(command: str, kind: str | None) -> None:
    assert exploration_kind(bash(command)) == kind


def test_file_tools_classify_by_name() -> None:
    def kind(name: str) -> str | None:
        return exploration_kind(ToolCall(id="c", name=name, arguments="{}"))

    assert [kind(n) for n in ("read_file", "search", "list_dir", "write_file", "edit_file")] == [
        "read",
        "search",
        "list",
        None,
        None,
    ]


def test_group_title_counts_kinds_errors_and_time() -> None:
    assert group_title({"read": 9, "search": 6}, 0, "41 sn") == "9 dosya okundu, 6 arama · 41 sn"
    assert group_title({"list": 1}, 2, "1.0 sn") == "1 klasör listelendi · 2 hata · 1.0 sn"


def test_plan_row_does_not_repeat_its_summary() -> None:
    call = ToolCall(id="c", name="update_plan", arguments="{}")
    event = finished(call, outcome="1/3 tamam · şimdi: Düzelt", summary="1/3 adım tamam")
    event = event.model_copy(update={"category": "plan"})
    assert row_text(event, ROOT) == "✓ Planı güncelledi · 1/3 tamam · şimdi: Düzelt"


def test_plain_stream_line_uses_the_same_glyph_and_reason_rules() -> None:
    from openhood.cli.render import live_outcome

    call = bash("make")
    bad_exit = finished(call, outcome="çıkış kodu 2 · 3 satır çıktı", exit_code=2)
    assert live_outcome(bad_exit) == "! Çalıştırdı · çıkış 2"
    ok = finished(call, outcome="çıkış kodu 0 · 3 satır çıktı", exit_code=0)
    assert live_outcome(ok) == "✓ Çalıştırdı · 3 satır çıktı"
    failed = finished(call, content="/work/proj/a.py: yok", is_error=True)
    assert live_outcome(failed, ROOT) == "✗ Çalıştıramadı · a.py: yok"


def test_error_summary_relativizes_paths_and_limits_size() -> None:
    from openhood.cli.tool_rows import error_summary

    assert error_summary("yok: /work/proj/src/a.py", ROOT) == "yok: src/a.py"
    assert "bilinmeyen" in error_summary(None, ROOT).lower()
    long = "\n".join(f"satır {i}" for i in range(20))
    shown = error_summary(long, ROOT)
    assert shown.count("\n") < 6 and shown.endswith("…")
    assert len(error_summary("x" * 2000, ROOT)) <= 501


def test_row_view_is_verb_first_with_the_outcome_dim_beside_it() -> None:
    event = finished(
        ToolCall(id="c", name="read_file", arguments="{}"),
        outcome="40 satır",
        summary="/work/proj/a/b.py",
    )
    view = finished_view(event, ROOT)
    assert (view.state, view.verb, view.target, view.note) == (
        "done",
        "Okudu",
        "a/b.py",
        "40 satır",
    )
    assert view.result == "" and view.plain() == f"{g.DOT} Okudu a/b.py  40 satır"
    spans = {view.content().plain[sp.start : sp.end]: sp.style for sp in view.content().spans}
    assert spans[g.DOT] == "$success" and spans["40 satır"] == "$text-muted"
    timed = finished_view(event, ROOT, "1,2 sn")
    assert timed.note == "40 satır · 1,2 sn"


def test_row_view_puts_warnings_and_failures_on_a_result_line_not_in_the_row_color() -> None:
    warn = finished_view(finished(bash("false"), outcome="çıkış kodu 1", exit_code=1), ROOT)
    assert warn.state == "warn" and warn.result == f"{g.WARN} çıkış 1" and warn.note == ""
    assert warn.plain() == f"{g.DOT} Çalıştırdı false\n   {g.CHILD} {g.WARN} çıkış 1"
    warned = [sp for sp in warn.content().spans if sp.style == "$warning"]
    assert [warn.content().plain[sp.start : sp.end] for sp in warned] == [g.DOT]  # bullet only

    bad = finished_view(finished(bash("x"), content="x: yok", is_error=True), ROOT)
    assert bad.state == "error" and bad.verb == "Çalıştıramadı"
    assert bad.result.startswith(f"{g.FAIL} ") and any(
        sp.style == "$error" for sp in bad.content().spans
    )

    edit = ToolCall(id="c", name="edit_file", arguments="{}")
    edited = finished_view(finished(edit, outcome="satır 13 · −1 +1", summary="a.py"), ROOT)
    assert edited.note == "+1 −1"  # the edit says how much changed, not where


def test_failure_reasons_are_turkish_and_free_of_tool_ids() -> None:
    read = ToolCall(id="c", name="read_file", arguments="{}")
    message = "yok.txt: no such file. Find the path with list_dir or search."
    view = finished_view(finished(read, content=message, is_error=True, summary="yok.txt"), ROOT)
    assert view.result == f"{g.FAIL} dosya yok"
    edit = ToolCall(id="c", name="edit_file", arguments="{}")
    gone = "a.py: old_text not found. Read the file again if it may have changed."
    view = finished_view(finished(edit, content=gone, is_error=True, summary="a.py"), ROOT)
    assert (
        view.result
        == f"{g.FAIL} {copy.reason_text(gone, 'a.py')}"
        == f"{g.FAIL} aranan metin dosyada yok"
    )


def test_running_row_says_what_is_running_with_a_trailing_mark() -> None:
    view = running_view(bash("pytest -q"), "", ROOT)
    assert view.state == "running" and view.verb == "Çalıştırıyor"
    assert view.plain() == f"{g.DOT} Çalıştırıyor pytest -q  {copy.RUNNING_MARK}"


@pytest.mark.skipif(os.name != "nt", reason="backslash paths are a Windows concern")
def test_windows_paths_relativize_with_either_separator_and_any_drive_case() -> None:
    root = Path("C:/work/proj")
    assert relativize(r"C:\work\proj\src\x.py", root) == "src/x.py"
    assert relativize(r"c:\WORK\proj/src/x.py", root) == "src/x.py"
    assert relativize(r"fail C:\work\proj", root) == "fail ."
    assert relativize(r"C:\work\proj-server\x", root) == r"C:\work\proj-server\x"


@pytest.mark.skipif(os.name != "nt", reason="backslash paths are a Windows concern")
def test_windows_relativize_leaves_escape_text_alone() -> None:
    root = Path("C:/work/proj")
    assert relativize(r"C:\work\proj\a.py\nnext", root) == r"a.py\nnext"
    assert relativize(r"C:\work\proj\a.py\n", root) == r"a.py\n"
    assert relativize(r"C:\work\proj\my dir\x.py", root) == r"my dir\x.py"


def test_posix_relativize_is_unchanged_by_backslash_text() -> None:
    assert relativize(r"/work/proj/a.py\nb", ROOT) == r"a.py\nb"
