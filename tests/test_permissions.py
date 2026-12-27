"""PermissionManager: izin ver / sor / reddet kararı, araç içeriğine bakmadan."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from openhood.core.permissions import Decision, PermissionManager, PermissionMode
from openhood.environments.local import LocalEnvironment
from openhood.messages import ToolCall
from openhood.tools.base import ToolRegistry
from openhood.tools.bash import Bash
from openhood.tools.delete_file import DeleteFile
from openhood.tools.edit_file import EditFile
from openhood.tools.read_file import ReadFile
from openhood.tools.search import Search
from openhood.tools.write_file import WriteFile


def make_manager(root: Path) -> PermissionManager:
    tools = ToolRegistry(
        [
            ReadFile(root=root),
            WriteFile(root=root),
            DeleteFile(root=root),
            EditFile(root=root),
            Search(root=root),
            Bash(LocalEnvironment(root)),
        ]
    )
    return PermissionManager(root, tools)


def test_read_only_tools_are_always_allowed(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    call = ToolCall(id="1", name="read_file", arguments='{"path": "a.txt"}')
    assert manager.decide(call) is Decision.ALLOW


def test_a_read_only_tool_escaping_root_is_denied(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    outside = ToolCall(id="1", name="read_file", arguments='{"path": "../../etc/passwd"}')

    assert manager.decide(outside) is Decision.DENY

    manager.mode = PermissionMode.BYPASS
    assert manager.decide(outside) is Decision.ALLOW


def test_mutating_tool_inside_root_asks(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    call = ToolCall(id="1", name="write_file", arguments='{"path": "a.txt", "content": "x"}')
    assert manager.decide(call) is Decision.ASK


def test_mutating_tool_escaping_root_is_denied(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    call = ToolCall(
        id="1", name="write_file", arguments='{"path": "../dışarı.txt", "content": "x"}'
    )
    assert manager.decide(call) is Decision.DENY


def test_edit_file_follows_the_same_path_rule(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    inside = ToolCall(
        id="1",
        name="edit_file",
        arguments='{"path": "a.txt", "old_text": "x", "new_text": "y"}',
    )
    outside = ToolCall(
        id="2",
        name="edit_file",
        arguments='{"path": "../a.txt", "old_text": "x", "new_text": "y"}',
    )
    assert manager.decide(inside) is Decision.ASK
    assert manager.decide(outside) is Decision.DENY


def test_bash_has_no_path_so_it_always_asks(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    call = ToolCall(id="1", name="bash", arguments='{"command": "ls"}')
    assert manager.decide(call) is Decision.ASK


def test_unknown_tool_is_allowed_through_to_its_own_error(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    call = ToolCall(id="1", name="yok_boyle_bir_arac", arguments="{}")
    assert manager.decide(call) is Decision.ALLOW


def test_malformed_arguments_fall_back_to_asking(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    call = ToolCall(id="1", name="write_file", arguments="bozuk json")
    assert manager.decide(call) is Decision.ASK


def test_granted_tool_is_allowed_without_asking_again(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    call = ToolCall(id="1", name="write_file", arguments='{"path": "a.txt", "content": "x"}')
    assert manager.decide(call) is Decision.ASK

    manager.grant("write_file")

    assert manager.decide(call) is Decision.ALLOW


def test_grant_does_not_cover_a_different_tool(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    manager.grant("write_file")

    call = ToolCall(id="1", name="edit_file", arguments='{"path": "a.txt", "content": "x"}')
    assert manager.decide(call) is Decision.ASK


def test_grant_does_not_override_a_path_escaping_root(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    manager.grant("write_file")

    call = ToolCall(
        id="1", name="write_file", arguments='{"path": "../dışarı.txt", "content": "x"}'
    )
    assert manager.decide(call) is Decision.DENY


def test_bypass_allows_everything_including_paths_outside_the_root(tmp_path: Path) -> None:
    root = tmp_path / "proje"
    root.mkdir()
    default = make_manager(root)
    bypass = make_manager(root)
    bypass.mode = PermissionMode.BYPASS
    for name in ("read_file", "write_file", "edit_file", "search", "bash"):
        assert bypass.policy(name) is Decision.ALLOW, name
    outside = ToolCall(
        id="w", name="write_file", arguments='{"path": "../dışarı.txt", "content": "x"}'
    )
    shell = ToolCall(id="b", name="bash", arguments='{"command": "ls"}')
    assert bypass.decide(outside) is Decision.ALLOW
    assert bypass.decide(shell) is Decision.ALLOW

    assert default.mode is PermissionMode.DEFAULT
    assert default.decide(outside) is Decision.DENY
    assert default.decide(shell) is Decision.ASK
    assert default.policy("write_file") is Decision.ASK


@pytest.mark.parametrize(
    "path", [".git/config", ".openhood/settings.json", ".claude/x", ".agents/a/b"]
)
def test_writes_into_protected_folders_ask_even_when_granted(tmp_path: Path, path: str) -> None:
    manager = make_manager(tmp_path)
    manager.grant("write_file")
    call = ToolCall(id="1", name="write_file", arguments=json.dumps({"path": path, "content": "x"}))
    assert manager.decide(call) is Decision.ASK
    plain = ToolCall(id="2", name="write_file", arguments='{"path": "a.txt", "content": "x"}')
    assert manager.decide(plain) is Decision.ALLOW


def test_a_link_into_a_protected_folder_asks_and_bypass_still_allows(
    tmp_path: Path, dir_link: Callable[[Path, Path], None]
) -> None:
    (tmp_path / ".git").mkdir()
    dir_link(tmp_path / ".git", tmp_path / "innocent")
    manager = make_manager(tmp_path)
    manager.grant("write_file")
    call = ToolCall(
        id="1", name="write_file", arguments='{"path": "innocent/config", "content": "x"}'
    )
    assert manager.decide(call) is Decision.ASK
    manager.mode = PermissionMode.BYPASS
    assert manager.decide(call) is Decision.ALLOW


def test_deleting_a_link_is_judged_by_the_link_not_its_target(
    tmp_path: Path, dir_link: Callable[[Path, Path], None]
) -> None:
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir()
    dir_link(outside, tmp_path / "link")
    manager = make_manager(tmp_path)
    call = ToolCall(id="1", name="delete_file", arguments='{"path": "link"}')
    assert manager.decide(call) is Decision.ASK  # not DENY: only the link is removed
