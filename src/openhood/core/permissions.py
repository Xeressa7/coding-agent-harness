"""İzin katmanı: PermissionManager (rapor Bölüm 16).

Her araç çağrısı çalışmadan önce buradan geçer ve üç karardan birini alır:
izin ver, kullanıcıya sor, reddet. Çalışma dizini dışına çıkan yollar
reddedilir. "Sor" kararında soruyu bu modül değil ön yüz sorar; ön yüz
`grant()` çağırırsa o araç bu PermissionManager yaşadığı sürece (bir
oturum) bir daha sorulmaz. Reddetme her zaman kazanır: grant edilmiş bir
araç yine de çalışma dizini dışına çıkarsa DENY sürer.
"""

import re
import sys
from dataclasses import dataclass
from enum import Enum, StrEnum
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from openhood.messages import ToolCall
from openhood.tools.base import Tool, ToolRegistry, is_credential_path, is_secret


class Decision(Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class PermissionMode(StrEnum):
    """Session permission mode; names match Claude Code's."""

    DEFAULT = "default"
    # Nothing is asked: every tool call is ALLOW, outside-root paths included.
    BYPASS = "bypassPermissions"


# İçeriği/durumu değiştirmeyen araç türleri: sormadan izin verilir. Yazma, komut ve
# ağ araçları sorulur (ağ isteği dışarıya veri taşıyabilir).
_HARMLESS = frozenset({"read", "search", "plan"})


# Folders whose files run code or change what the agent trusts (git config and hooks, project
# hooks, skills, agent instructions): a write there is asked every time, session grant or not.
PROTECTED_FOLDERS = frozenset({".git", ".openhood", ".agents", ".claude"})
# Tools that act on a symlink itself, not on its target.
_LINK_NOT_FOLLOWED = frozenset({"delete_file"})

# Crew roles that may change files; every other role only reads.
WRITER_ROLES = frozenset({"worker"})
# Files that change what the next session is told: the leader writes them, and asks first.
_INSTRUCTION_FILES = frozenset({"agents.md", "claude.md"})
# Besides PROTECTED_FOLDERS: git hooks, editor tasks and the project's memory; files a shell, git or
# another agent reads and trusts.
_WORKER_FOLDERS = PROTECTED_FOLDERS | {".husky", ".vscode", ".memory"}
_TRUSTED_FILES = _INSTRUCTION_FILES | {".envrc", ".git-credentials", ".mcp.json"}
# What an interpreter's folder holds when the project folder itself is the virtual environment.
_INTERPRETER_PARTS = frozenset({"lib", "lib64", "dlls", "scripts", "bin", "include", "pyvenv.cfg"})
# Never the outcome of a text tool, and Windows runs `git.exe` from the current folder.
_PROGRAM_SUFFIXES = (".exe", ".com", ".dll", ".scr")
_SHORT_NAME = re.compile(r"~\d+(\.|$)")  # a Windows 8.3 name may stand for `.git`


@dataclass(frozen=True)
class RolePolicy:
    """What a delegated crew part may do. It is decided before bypass mode and grants, so
    neither the saved settings nor extra command-line flags can widen it.

    Accepted limit: when the project is openhood's own source, a worker may edit the program that
    enforces this, and the next child runs the edited code."""

    role: str
    writes: frozenset[str] = frozenset()  # write tools the leader may use itself

    def may_use(self, tool: Tool[Any]) -> bool:
        """Whether the role has this tool at all; a write is judged again by its path."""
        if tool.category in _HARMLESS:
            return True
        return tool.category == "write" and self.role in WRITER_ROLES and tool.name in self.writes


class PermissionManager:
    """Her araç çağrısı için ALLOW/ASK/DENY kararı verir; "sor" kararında kendisi sormaz."""

    def __init__(
        self,
        root: Path,
        tools: ToolRegistry,
        mode: PermissionMode = PermissionMode.DEFAULT,
        role: RolePolicy | None = None,
    ) -> None:
        """role: this process is a crew part; its policy replaces mode and grants."""
        self._root = root.resolve()
        self._tools = tools
        self._always_allowed: set[str] = set()
        self.mode = mode
        self._role = role

    @property
    def bypass(self) -> bool:
        return self.mode is PermissionMode.BYPASS and self._role is None

    def policy(self, name: str) -> Decision:
        """Aracın genel kuralı (yol denetimi hariç): sormadan mı çalışır, sorar mı?"""
        if self._role is not None:
            tool = self._tools.get(name)
            return Decision.ALLOW if tool and self._role.may_use(tool) else Decision.DENY
        if self.bypass or self._harmless(name) or name in self._always_allowed:
            return Decision.ALLOW
        return Decision.ASK

    def _harmless(self, name: str) -> bool:
        tool = self._tools.get(name)
        return tool is not None and tool.category in _HARMLESS

    def read_only(self, name: str) -> bool:
        """Read/search/plan tool: never asks, may run in parallel with its neighbours."""
        return self._harmless(name)

    def grant(self, name: str) -> None:
        """Bu araç için kalan oturum boyunca bir daha sorma; DENY yine de kazanır."""
        self._always_allowed.add(name)

    def writable(self, attended: bool) -> frozenset[str]:
        """Write tools this session may use itself, asking when somebody can answer. A crew
        worker gets these and no others."""
        usable = {Decision.ALLOW, Decision.ASK} if attended else {Decision.ALLOW}
        return frozenset(name for name in self._tools.writers() if self.policy(name) in usable)

    def _role_decision(self, call: ToolCall, role: RolePolicy) -> Decision:
        """Crew part: allowed or refused, never asked. What cannot be judged is refused."""
        tool = self._tools.get(call.name)
        if tool is None:
            return Decision.ALLOW  # nothing runs: the registry answers with its own error
        if not role.may_use(tool):
            return Decision.DENY
        path = self._requested_path(call, tool)
        if tool.category != "write":
            inside = path is None or path.is_relative_to(self._root)
            return Decision.ALLOW if inside else Decision.DENY
        return Decision.ALLOW if path is not None and self._plain_file(path) else Decision.DENY

    def _plain_file(self, path: Path) -> bool:
        """An ordinary project file, both as it is named and where links lead: not in a
        protected folder, no secret, no program, no agent instructions."""
        try:
            candidates = {path, path.resolve()}
        except (ValueError, OSError):
            return False
        for candidate in candidates:
            if not candidate.is_relative_to(self._root) or is_credential_path(candidate):
                return False
            # Windows drops trailing dots and spaces: `.env.` is `.env`.
            names = [
                part.rstrip(". ").casefold() for part in candidate.relative_to(self._root).parts
            ]
            if not names or any(
                not name or ":" in name or _SHORT_NAME.search(name) for name in names
            ):
                return False
            if any(name in _WORKER_FOLDERS for name in names):
                return False
            if self._in_interpreter(candidate, names[0]):
                return False
            if names[-1] in _TRUSTED_FILES or names[-1].endswith(_PROGRAM_SUFFIXES):
                return False
            if is_secret(self._root.joinpath(*names)):
                return False
        return True

    def _in_interpreter(self, path: Path, top: str) -> bool:
        """Part of the Python this openhood runs on, when that lives in the project: a `.pth` or
        a module there runs as the next child starts."""
        for prefix in {Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve()}:
            if prefix == self._root:
                if top in _INTERPRETER_PARTS:
                    return True
            elif prefix.is_relative_to(self._root) and path.is_relative_to(prefix):
                return True
        return False

    def decide(self, call: ToolCall) -> Decision:
        if self._role is not None:
            return self._role_decision(call, self._role)
        if self.bypass:
            return Decision.ALLOW
        tool = self._tools.get(call.name)
        if tool is None:
            # Tanınmayan araç: soracak bir şey yok, ToolRegistry kendi hatasını üretsin.
            return Decision.ALLOW
        # Yol denetimi zararsızlıktan önce gelir: read_file ile `../../etc/passwd`
        # istemek de reddedilir (araç kendi de reddeder; bu ikinci kemer).
        path = self._requested_path(call, tool)
        if path is not None and not path.is_relative_to(self._root):
            return Decision.DENY
        if tool.category == "write" and path is not None and self._protected(path):
            return Decision.ASK
        if self._harmless(call.name) or call.name in self._always_allowed:
            return Decision.ALLOW
        return Decision.ALLOW if self._tools.needs_no_question(call) else Decision.ASK

    def _protected(self, path: Path) -> bool:
        """True when the target or the link's real target is inside a protected folder."""
        candidates = {path, path.resolve()}
        for candidate in candidates:
            if not candidate.is_relative_to(self._root):
                continue
            parts = candidate.relative_to(self._root).parts
            if any(part.lower() in PROTECTED_FOLDERS for part in parts):
                return True
        return False

    def _requested_path(self, call: ToolCall, tool: Tool[Any]) -> Path | None:
        """Çağrının hedef aldığı yol; argümanlar bozuksa ya da aracın yol argümanı
        yoksa (örn. bash) None döner."""
        try:
            params = tool.params_model.model_validate_json(call.arguments)
        except ValidationError:
            return None
        raw = getattr(params, "path", None)
        if not isinstance(raw, str):
            return None
        try:
            joined = self._root / raw
            if tool.name in _LINK_NOT_FOLLOWED and joined.name not in ("", ".", ".."):
                return joined.parent.resolve() / joined.name
            return joined.resolve()
        except (ValueError, OSError):  # NUL byte or unreadable path: the tool reports it
            return None
