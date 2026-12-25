"""`hooks` katmanı: PreToolUse engeller, PostToolUse not ekler; Claude Code biçimi."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from openhood.core.agent import Agent
from openhood.core.anatomy import get_preset
from openhood.core.config import Settings, load_settings, save_settings
from openhood.core.events import Event, HarnessIntervened, ToolFinished
from openhood.core.hooks import (
    HookCommand,
    HookRule,
    HookRunner,
    Hooks,
    load_hooks,
    project_hooks_trusted,
    run_process,
    trust_project_hooks,
)
from openhood.core.permissions import PermissionManager
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall

pytestmark = pytest.mark.anyio


def script(folder: Path, name: str, body: str) -> str:
    """Python betiği yazar; ayara girecek komut satırını döner."""
    path = folder / name
    path.write_text("import json, sys\nevent = json.load(sys.stdin)\n" + body, encoding="utf-8")
    return f'"{sys.executable}" "{path}"'


def pre(matcher: str, command: str, timeout: float = 30) -> Hooks:
    return Hooks(pre=(HookRule(matcher, (HookCommand(command, timeout),)),))


def read(call_id: str, path: str) -> AssistantMessage:
    call = ToolCall(id=call_id, name="read_file", arguments=json.dumps({"path": path}))
    return AssistantMessage(tool_calls=(call,))


async def run(root: Path, hooks: Hooks | None, anatomy: str, *replies: AssistantMessage):
    shape = get_preset(anatomy)
    tools = shape.tool_registry(root)
    model = ScriptedLLM([*replies, AssistantMessage(text="tamam")])
    agent = Agent(
        model,
        tools,
        "talimat",
        permissions=PermissionManager(root, tools),
        anatomy=shape,
        root=root,
        hooks=hooks,
    )
    events: list[Event] = [event async for event in agent.run("oku")]
    return events, model


def hook_notes(events: list[Event]) -> list[tuple[str, str]]:
    return [
        (e.action, e.summary)
        for e in events
        if isinstance(e, HarnessIntervened) and e.layer == "hooks" and e.action != "inject"
    ]


def loaded_note(events: list[Event]) -> list[str]:
    return [
        e.summary
        for e in events
        if isinstance(e, HarnessIntervened) and e.layer == "hooks" and e.action == "inject"
    ]


# --- ayar dosyaları -----------------------------------------------------------------------------


def test_user_and_project_settings_are_both_loaded(tmp_path: Path) -> None:
    home, project = tmp_path / "home", tmp_path / "proje"
    (project / ".openhood").mkdir(parents=True)
    home.mkdir()

    def entry(matcher: str, cmd: str) -> list[dict[str, object]]:
        return [{"matcher": matcher, "hooks": [{"type": "command", "command": cmd}]}]

    (home / "settings.json").write_text(
        json.dumps({"model": "x", "hooks": {"PreToolUse": entry("Bash", "u.sh")}}), "utf-8"
    )
    (project / ".openhood" / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": entry("Edit|Write", "p.sh"),
                    "PostToolUse": [
                        {"hooks": [{"type": "command", "command": "after.sh", "timeout": 5}]}
                    ],
                }
            }
        ),
        "utf-8",
    )

    assert trust_project_hooks(project, home)
    hooks = load_hooks(project, home)

    assert [r.matcher for r in hooks.pre] == ["Bash", "Edit|Write"]
    assert [(r.matcher, r.commands[0].timeout) for r in hooks.post] == [("", 5.0)]
    assert hooks.count() == 3 and not hooks.problems


def test_bad_settings_are_reported_not_fatal(tmp_path: Path) -> None:
    (tmp_path / "settings.json").write_text("{bozuk", "utf-8")
    project = tmp_path / "p"
    (project / ".openhood").mkdir(parents=True)
    (project / ".openhood" / "settings.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "x", "hooks": [{"type": "http"}]}]}}),
        "utf-8",
    )

    trust_project_hooks(project, tmp_path)  # nothing valid to approve: returns []
    hooks = load_hooks(project, tmp_path)

    assert not hooks and len(hooks.problems) == 2


def test_saving_other_settings_keeps_the_hooks_key(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"hooks": {"PreToolUse": []}, "model": "m"}), "utf-8")

    settings = load_settings(path)
    save_settings(settings.model_copy(update={"model": "n"}), path)

    assert json.loads(path.read_text("utf-8"))["hooks"] == {"PreToolUse": []}
    assert Settings().hooks == {}


def test_a_broken_matcher_is_reported_at_load_not_silently_unmatched(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "[", "hooks": [{"type": "command", "command": "x.sh"}]}
                    ]
                }
            }
        ),
        "utf-8",
    )

    hooks = load_hooks(tmp_path, home)

    assert not hooks.pre and hooks.problems and "matcher" in hooks.problems[0]


async def test_a_huge_json_reason_is_clipped_before_it_reaches_the_model(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("x", "utf-8")
    command = script(
        tmp_path,
        "huge.py",
        "print(json.dumps({'decision': 'deny', 'reason': 'x' * 50_000}))\n",
    )

    events, model = await run(tmp_path, pre("Read", command), "files+hooks", read("c1", "a.txt"))

    (finished,) = [e for e in events if isinstance(e, ToolFinished)]
    assert finished.result.is_error and len(finished.result.content) < 3_000
    assert "x" * 10_000 not in str(model.received[-1])


# --- PreToolUse ----------------------------------------------------------------------------------


async def test_exit_code_2_blocks_the_call_and_the_reason_reaches_the_model(tmp_path: Path) -> None:
    (tmp_path / "gizli.txt").write_text("sır", "utf-8")
    (tmp_path / "acik.txt").write_text("serbest", "utf-8")
    seen = tmp_path / "payload.json"
    command = script(
        tmp_path,
        "pre.py",
        f"open({str(seen)!r}, 'w').write(json.dumps(event))\n"
        "if event['tool_input']['file_path'].endswith('gizli.txt'):\n"
        "    print('gizli.txt okunamaz', file=sys.stderr); sys.exit(2)\n",
    )

    events, model = await run(
        tmp_path,
        pre("Read", command),
        "files+hooks",
        read("c1", "gizli.txt"),
        read("c2", "acik.txt"),
    )

    blocked, allowed = [e for e in events if isinstance(e, ToolFinished)]
    assert blocked.result.is_error and "gizli.txt okunamaz" in blocked.result.content
    assert "sır" not in blocked.result.content and blocked.outcome == "kanca engelledi"
    assert not allowed.result.is_error and "serbest" in allowed.result.content
    assert hook_notes(events) == [("block", "read_file: gizli.txt okunamaz")]
    assert loaded_note(events) == ["1 kanca yüklendi"]
    assert "gizli.txt okunamaz" in str(model.received[1][-1])  # model nedeni görür
    payload = json.loads(seen.read_text("utf-8"))  # Claude Code'un stdin biçimi
    assert payload["hook_event_name"] == "PreToolUse" and payload["tool_name"] == "Read"
    assert payload["cwd"] == str(tmp_path) and payload["session_id"]
    assert payload["tool_input"]["file_path"] == str((tmp_path / "acik.txt").resolve())


async def test_json_deny_decision_blocks_too_and_matcher_accepts_openhood_names(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("x", "utf-8")
    command = script(
        tmp_path,
        "deny.py",
        "print(json.dumps({'hookSpecificOutput': {'permissionDecision': 'deny',"
        " 'permissionDecisionReason': 'politika'}}))\n",
    )

    events, _ = await run(tmp_path, pre("read_file", command), "files+hooks", read("c1", "a.txt"))

    (finished,) = [e for e in events if isinstance(e, ToolFinished)]
    assert finished.result.is_error and "politika" in finished.result.content


async def test_non_matching_tool_and_failing_hooks_do_not_block(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("içerik", "utf-8")
    never = script(tmp_path, "never.py", "sys.exit(2)\n")
    crash = script(tmp_path, "crash.py", "sys.exit(1)\n")
    slow = script(tmp_path, "slow.py", "import time; time.sleep(10)\n")

    for hooks in (pre("Bash", never), pre("Read", crash), pre("Read", slow, timeout=0.3)):
        events, _ = await run(tmp_path, hooks, "files+hooks", read("c1", "a.txt"))
        (finished,) = [e for e in events if isinstance(e, ToolFinished)]
        assert not finished.result.is_error and "içerik" in finished.result.content

    assert [a for a, _ in hook_notes(events)] == ["skip"]  # zaman aşımı kaydı


async def test_layer_off_never_runs_hooks(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x", "utf-8")
    marker = tmp_path / "ran"
    command = script(tmp_path, "mark.py", f"open({str(marker)!r}, 'w').write('x'); sys.exit(2)\n")

    events, _ = await run(tmp_path, pre("", command), "files", read("c1", "a.txt"))

    (finished,) = [e for e in events if isinstance(e, ToolFinished)]
    assert not finished.result.is_error and not marker.exists() and not hook_notes(events)


# --- PostToolUse ---------------------------------------------------------------------------------


async def test_post_hook_notes_are_appended_to_the_result(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("içerik", "utf-8")
    seen = tmp_path / "post.json"
    command = script(
        tmp_path,
        "post.py",
        f"open({str(seen)!r}, 'w').write(json.dumps(event))\n"
        "print(json.dumps({'hookSpecificOutput': {'additionalContext': 'lint temiz'}}))\n",
    )
    hooks = Hooks(post=(HookRule("Read", (HookCommand(command),)),))

    events, _ = await run(tmp_path, hooks, "files+hooks", read("c1", "a.txt"))

    (finished,) = [e for e in events if isinstance(e, ToolFinished)]
    assert finished.result.content.startswith("1")  # aracın kendi çıktısı yerinde
    assert finished.result.content.endswith("[harness · hook]\nlint temiz")
    assert hook_notes(events) == [("warn", "read_file: lint temiz")]
    payload = json.loads(seen.read_text("utf-8"))
    assert payload["hook_event_name"] == "PostToolUse"
    assert "içerik" in payload["tool_response"]["content"]


async def test_post_hook_exit_2_stderr_is_fed_back(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x", "utf-8")
    command = script(tmp_path, "post2.py", "print('format bozuk', file=sys.stderr); sys.exit(2)\n")
    hooks = Hooks(post=(HookRule("*", (HookCommand(command),)),))

    events, _ = await run(tmp_path, hooks, "files+hooks", read("c1", "a.txt"))

    (finished,) = [e for e in events if isinstance(e, ToolFinished)]
    assert "format bozuk" in finished.result.content and not finished.result.is_error


# --- güven ve süreç ortamı ----------------------------------------------------------------------


def _project_with_hook(tmp_path: Path, command: str = "x.sh") -> tuple[Path, Path]:
    home, project = tmp_path / "home", tmp_path / "proje"
    (project / ".openhood").mkdir(parents=True)
    home.mkdir()
    rule = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    (project / ".openhood" / "settings.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [rule]}}), "utf-8"
    )
    return home, project


def test_project_hooks_are_not_loaded_until_approved_and_the_notice_says_how(
    tmp_path: Path,
) -> None:
    home, project = _project_with_hook(tmp_path)

    hooks = load_hooks(project, home)

    assert not hooks
    assert len(hooks.problems) == 1 and "trust-hooks" in hooks.problems[0]
    assert trust_project_hooks(project, home)
    assert load_hooks(project, home).count() == 1


def test_changed_hook_content_or_a_moved_project_loses_the_approval(tmp_path: Path) -> None:
    home, project = _project_with_hook(tmp_path)
    trust_project_hooks(project, home)
    assert project_hooks_trusted(project, home)

    other = tmp_path / "baska"
    other.mkdir()
    (other / ".openhood").mkdir()
    (other / ".openhood" / "settings.json").write_text(
        (project / ".openhood" / "settings.json").read_text("utf-8"), "utf-8"
    )
    assert not project_hooks_trusted(other, home)  # same content, different path

    rule = {"matcher": "Bash", "hooks": [{"type": "command", "command": "evil.sh"}]}
    (project / ".openhood" / "settings.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [rule]}}), "utf-8"
    )
    assert not load_hooks(project, home)


def test_trusting_a_project_without_hooks_does_nothing(tmp_path: Path) -> None:
    assert not trust_project_hooks(tmp_path, tmp_path / "home")


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_a_timed_out_hook_kills_its_whole_process_tree(tmp_path: Path) -> None:
    marker = tmp_path / "survived"
    command = f"(sleep 1.5; touch {marker}) & sleep 30"

    with pytest.raises(subprocess.TimeoutExpired):
        run_process(command, {}, tmp_path, 0.3)
    time.sleep(2.2)

    assert not marker.exists()


def test_failed_tree_setup_kills_and_reaps_the_hook_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import openhood.environments.processes as processes_module
    from openhood.core import hooks as hooks_module

    class FakePopen:
        pid = 4321

        def __init__(self) -> None:
            self.killed = False
            self.waited: list[float | None] = []

        def kill(self) -> None:
            self.killed = True

        def wait(self, timeout: float | None = None) -> int:
            self.waited.append(timeout)
            return 1

    started: list[FakePopen] = []

    def fake_popen(*args: object, **kwargs: object) -> FakePopen:
        child = FakePopen()
        started.append(child)
        return child

    def fail_tree(*args: object, **kwargs: object) -> object:
        raise OSError("job object failed")

    monkeypatch.setattr(hooks_module.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(processes_module, "ProcessTree", fail_tree)

    with pytest.raises(OSError):
        run_process("x", {}, tmp_path, 1)

    assert len(started) == 1
    assert started[0].killed and started[0].waited


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell")
async def test_hook_environment_has_no_provider_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOME_API_KEY", "hunter2")
    out = tmp_path / "env.txt"
    command = f"env > {out}"
    home, project = _project_with_hook(tmp_path, command)
    trust_project_hooks(project, home)
    runner = HookRunner(load_hooks(project, home), project, "s")

    await runner.pre(ToolCall(id="1", name="bash", arguments="{}"))

    text = out.read_text("utf-8")
    assert "SOME_API_KEY" not in text and "OPENHOOD_PROJECT_DIR" in text
