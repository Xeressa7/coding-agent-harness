"""İzin katmanı: PermissionManager (rapor Bölüm 16).

Her araç çağrısı çalışmadan önce buradan geçer ve üç karardan birini alır:
izin ver, kullanıcıya sor, reddet. Çalışma dizini dışına çıkan yollar
reddedilir. "Sor" kararında soruyu bu modül değil ön yüz sorar; ön yüz
`grant()` çağırırsa o araç bu PermissionManager yaşadığı sürece (bir
oturum) bir daha sorulmaz. Reddetme her zaman kazanır: grant edilmiş bir
araç yine de çalışma dizini dışına çıkarsa DENY sürer.
"""

from enum import Enum, StrEnum
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from openhood.messages import ToolCall
from openhood.tools.base import Tool, ToolRegistry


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


class PermissionManager:
    """Her araç çağrısı için ALLOW/ASK/DENY kararı verir; "sor" kararında kendisi sormaz."""

    def __init__(
        self, root: Path, tools: ToolRegistry, mode: PermissionMode = PermissionMode.DEFAULT
    ) -> None:
        self._root = root.resolve()
        self._tools = tools
        self._always_allowed: set[str] = set()
        self.mode = mode

    @property
    def bypass(self) -> bool:
        return self.mode is PermissionMode.BYPASS

    def policy(self, name: str) -> Decision:
        """Aracın genel kuralı (yol denetimi hariç): sormadan mı çalışır, sorar mı?"""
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

    def decide(self, call: ToolCall) -> Decision:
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
        return Decision.ASK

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
