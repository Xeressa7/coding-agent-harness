"""Kancalar (anatomi katmanı `hooks`): araç çağrısından önce/sonra kabuk komutu çalıştırır.

Biçim Claude Code'unkiyle uyumludur: `~/.openhood/settings.json` ve projenin
`.openhood/settings.json` dosyalarındaki `hooks` anahtarı

    {"hooks": {"PreToolUse": [{"matcher": "Bash|Edit", "hooks": [
        {"type": "command", "command": "./check.sh", "timeout": 30}]}]}}

Komut stdin'den JSON alır (`session_id`, `cwd`, `hook_event_name`, `tool_name`, `tool_input`;
PostToolUse'ta `tool_response`). Araç adları Claude Code'un adlarıdır (Read, Edit, Bash...);
`matcher` hem o adla hem openhood adıyla (`read_file`) eşleşen bir düzenli ifadedir.

- PreToolUse: çıkış kodu 2 (mesaj stderr'de) ya da stdout'ta `{"decision": "deny"|"block",
  "reason": ...}` / `hookSpecificOutput.permissionDecision: "deny"` çağrıyı engeller; neden
  modele araç hatası olarak döner.
- PostToolUse: çıkış kodu 2 stderr'i, ya da stdout'taki `additionalContext` / `reason`
  sonuca not olarak eklenir.
- Başka çıkış kodu, zaman aşımı ve çalışmayan komut çağrıyı etkilemez; kayda "skip" düşer.

Proje dosyası depodan gelir, yani güvenilmeyen girdidir: projenin kancaları yalnız kullanıcı
o proje yolu ve kanca içeriği için onay verdiyse (`trust_project_hooks`, `openhood trust-hooks`)
yüklenir; içerik değişince onay düşer. Kancalar harness'ın kabuk ortamıyla (sağlayıcı
anahtarları süzülmüş) çalışır. Yalın program adı yalnız PATH'te aranır: Windows'ta projedeki
bir betik yoluyla çağrılır (`.\\check.bat`). Aynı süreç çalıştırıcısını hafıza katmanının
`ctx` çağrısı da kullanır (core/project_context.py).
"""

import asyncio
import contextlib
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from openhood.core.config import OPENHOOD_HOME
from openhood.environments.local import command_environment
from openhood.environments.processes import (
    NO_CURRENT_FOLDER,
    spawn_options,
    tree_for_process,
)
from openhood.messages import ToolCall, ToolResult

DEFAULT_TIMEOUT_SECONDS = 60.0
BLOCK_CODE = 2
MAX_HOOK_TEXT = 2000  # hook text reaches the model and the session log: keep it bounded

# openhood araç adı → Claude Code'un adı (kanca betiklerinin beklediği).
CLAUDE_TOOL_NAMES = {
    "read_file": "Read",
    "edit_file": "Edit",
    "write_file": "Write",
    "delete_file": "Delete",
    "bash": "Bash",
    "search": "Grep",
    "list_dir": "LS",
    "fetch_url": "WebFetch",
}


@dataclass(frozen=True)
class HookRun:
    code: int
    stdout: str
    stderr: str


def run_process(
    argv: Sequence[str] | str,
    payload: dict[str, object],
    cwd: Path,
    timeout: float,
    env: dict[str, str] | None = None,
) -> HookRun:
    """Komutu JSON yükü stdin'e verilerek çalıştırır; `str` kabukla, liste doğrudan çalışır.

    Süreç kendi oturumunda başlar: zaman aşımında kabukla birlikte bütün süreç ağacı ölür."""
    process = subprocess.Popen(
        argv,
        shell=isinstance(argv, str),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
        # A bare program name means the one on PATH, never a file of the project (Windows).
        env={**(command_environment() if env is None else env), **NO_CURRENT_FOLDER},
        **spawn_options(),
    )
    tree = tree_for_process(process)
    try:
        out, err = process.communicate(json.dumps(payload), timeout=timeout)
    except BaseException:
        tree.kill()
        with contextlib.suppress(subprocess.TimeoutExpired, OSError, ValueError):
            process.communicate(timeout=5)
        raise
    finally:
        tree.close()
    return HookRun(process.returncode, out, err)


def json_field(data: object, key: str) -> object:
    """JSON nesnesinin alanı; nesne değilse ya da alan yoksa None."""
    if not isinstance(data, dict):
        return None
    return cast("dict[str, object]", data).get(key)


def additional_context(out: str) -> str | None:
    """Kanca çıktısındaki modele gidecek ek bağlam; JSON değilse düz metnin kendisi."""
    if not out.strip():
        return None
    try:
        data: object = json.loads(out)
    except json.JSONDecodeError:
        return out.strip()
    # Beklenmeyen biçim (liste, null, sayı…) çökertmez: not yok sayılır.
    extra = json_field(json_field(data, "hookSpecificOutput"), "additionalContext")
    return extra.strip() if isinstance(extra, str) and extra.strip() else None


@dataclass(frozen=True)
class HookCommand:
    command: str
    timeout: float = DEFAULT_TIMEOUT_SECONDS


@dataclass(frozen=True)
class HookRule:
    matcher: str  # boş ya da "*": her araç
    commands: tuple[HookCommand, ...]

    def matches(self, *names: str) -> bool:
        if self.matcher in ("", "*"):
            return True
        try:
            return any(re.fullmatch(self.matcher, name) for name in names)
        except re.error:
            return False


@dataclass(frozen=True)
class Hooks:
    pre: tuple[HookRule, ...] = ()
    post: tuple[HookRule, ...] = ()
    problems: tuple[str, ...] = ()  # okunamayan dosya ya da bozuk giriş

    def __bool__(self) -> bool:
        return bool(self.pre or self.post)

    def checks(self, tool: str) -> bool:
        """Whether a PreToolUse hook looks at this tool, so it could block a call."""
        names = (CLAUDE_TOOL_NAMES.get(tool, tool), tool)
        return any(rule.matches(*names) for rule in self.pre)

    def count(self) -> int:
        return sum(len(rule.commands) for rule in (*self.pre, *self.post))


def _rules(raw: object, source: str, problems: list[str]) -> list[HookRule]:
    rules: list[HookRule] = []
    if not isinstance(raw, list):
        problems.append(f"{source}: kanca listesi bekleniyordu")
        return rules
    for entry in cast("list[object]", raw):
        raw_matcher = json_field(entry, "matcher")
        matcher = raw_matcher if isinstance(raw_matcher, str) else ""
        if matcher not in ("", "*"):
            try:
                re.compile(matcher)
            except re.error as exc:
                # Sessizce eşleşmemek fail-open olurdu: bozuk matcher yüklemede söylenir.
                problems.append(f"{source}: geçersiz matcher {matcher!r} ({exc})")
                continue
        listed = json_field(entry, "hooks")
        if not isinstance(listed, list):
            problems.append(f"{source}: `hooks` listesi olmayan giriş atlandı")
            continue
        commands: list[HookCommand] = []
        for item in cast("list[object]", listed):
            command = json_field(item, "command")
            timeout = json_field(item, "timeout")
            if json_field(item, "type") != "command" or not isinstance(command, str):
                problems.append(f"{source}: yalnız type=command kancaları desteklenir")
                continue
            seconds = float(timeout) if isinstance(timeout, (int, float)) and timeout > 0 else None
            commands.append(HookCommand(command, seconds or DEFAULT_TIMEOUT_SECONDS))
        if commands:
            rules.append(HookRule(matcher, tuple(commands)))
    return rules


TRUST_FILE = "trusted-hooks.json"


def _digest(section: object) -> str | None:
    """Digest of a `hooks` section; None when it is empty."""
    if not section:
        return None
    canonical = json.dumps(section, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _trust_table(home: Path) -> dict[str, str]:
    try:
        raw: object = json.loads((home / TRUST_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    table = cast("dict[str, object]", raw)
    return {k: v for k, v in table.items() if isinstance(v, str)}


def _project_section(root: Path) -> object:
    try:
        data: object = json.loads(
            (root / ".openhood" / "settings.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    return json_field(data, "hooks")


def _commands_of(section: object) -> list[str]:
    if not isinstance(section, dict):
        return []
    table = cast("dict[str, object]", section)
    rules = [
        *_rules(table.get("PreToolUse", []), "", []),
        *_rules(table.get("PostToolUse", []), "", []),
    ]
    return [c.command for rule in rules for c in rule.commands]


def project_hooks_trusted(root: Path, home: Path = OPENHOOD_HOME) -> bool:
    """True when the user approved this project path with its current hooks content."""
    digest = _digest(_project_section(root))
    return digest is not None and _trust_table(home).get(str(root.resolve())) == digest


def trust_project_hooks(root: Path, home: Path = OPENHOOD_HOME) -> list[str]:
    """Records the user's approval of the project's current hooks and returns the commands
    approved (empty: the project has no hooks, nothing recorded)."""
    section = _project_section(root)
    digest = _digest(section)
    commands = _commands_of(section)
    if digest is None or not commands:
        return []
    table = _trust_table(home)
    table[str(root.resolve())] = digest
    home.mkdir(parents=True, exist_ok=True)
    target = home / TRUST_FILE
    temporary = target.with_name(TRUST_FILE + ".tmp")
    temporary.write_text(json.dumps(table, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, target)
    return commands


def untrusted_notice(path: Path) -> str:
    return (
        f"{path}: proje kancalarına izin verilmediği için yüklenmedi. "
        "Dosyayı ve çağırdığı betikleri gözden geçirip `openhood trust-hooks` ile izin ver"
    )


def load_hooks(root: Path, home: Path = OPENHOOD_HOME) -> Hooks:
    """Kullanıcı ayarı önce, proje ayarı sonra; proje kancaları yalnız onaylıysa yüklenir.

    Her dosya bir kez okunur: onay denetimi ile yüklenen içerik aynı okumadan gelir."""
    pre: list[HookRule] = []
    post: list[HookRule] = []
    problems: list[str] = []
    project = root / ".openhood" / "settings.json"
    for path in (home / "settings.json", project):
        if not path.is_file():
            continue
        try:
            data: object = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"{path}: okunamadı ({exc})")
            continue
        section = json_field(data, "hooks")
        if not isinstance(section, dict):
            continue
        if path == project:
            digest = _digest(section)
            if digest is not None and _trust_table(home).get(str(root.resolve())) != digest:
                problems.append(untrusted_notice(path))
                continue
        table = cast("dict[str, object]", section)
        if "PreToolUse" in table:
            pre += _rules(table["PreToolUse"], f"{path} PreToolUse", problems)
        if "PostToolUse" in table:
            post += _rules(table["PostToolUse"], f"{path} PostToolUse", problems)
    return Hooks(tuple(pre), tuple(post), tuple(problems))


@dataclass(frozen=True)
class HookOutcome:
    blocked: bool = False
    message: str = ""  # engelleme nedeni (Pre) ya da modele eklenecek not (Post)
    problems: tuple[str, ...] = field(default=())  # çalışmayan kancalar; çağrıyı etkilemez


def _reason(run: HookRun) -> str:
    return (run.stderr.strip() or run.stdout.strip() or "neden belirtilmedi")[:MAX_HOOK_TEXT]


class HookRunner:
    """Bir ajan için kancaları araç çağrılarında çalıştırır."""

    def __init__(self, hooks: Hooks, root: Path, session_id: str) -> None:
        self.hooks = hooks
        self._root = root
        self._session_id = session_id

    def _payload(self, event: str, call: ToolCall) -> dict[str, object]:
        try:
            parsed: object = json.loads(call.arguments)
        except json.JSONDecodeError:
            parsed = {}
        arguments = dict(cast("dict[str, Any]", parsed)) if isinstance(parsed, dict) else {}
        path = arguments.get("path")
        if isinstance(path, str):  # Claude Code'un dosya araçları `file_path` ister
            arguments.setdefault("file_path", str((self._root / path).resolve()))
        return {
            "session_id": self._session_id,
            "cwd": str(self._root),
            "hook_event_name": event,
            "tool_name": CLAUDE_TOOL_NAMES.get(call.name, call.name),
            "tool_input": arguments,
        }

    async def _run(
        self, rules: tuple[HookRule, ...], call: ToolCall, payload: dict[str, object]
    ) -> list[tuple[HookRun | None, str]]:
        """Eşleşen kancaların (çıktı, hata) çiftleri; çalışmayan kanca için çıktı None."""
        names = (CLAUDE_TOOL_NAMES.get(call.name, call.name), call.name)
        env = {
            **command_environment(),
            "OPENHOOD_PROJECT_DIR": str(self._root),
            "CLAUDE_PROJECT_DIR": str(self._root),
        }
        runs: list[tuple[HookRun | None, str]] = []
        for rule in rules:
            if not rule.matches(*names):
                continue
            for hook in rule.commands:
                try:
                    done = await asyncio.to_thread(
                        run_process, hook.command, payload, self._root, hook.timeout, env
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    runs.append((None, f"kanca çalışmadı ({hook.command}): {exc}"))
                else:
                    runs.append((done, hook.command))
        return runs

    async def pre(self, call: ToolCall) -> HookOutcome:
        """Çağrı çalışmadan önce; ilk engelleyen kanca kazanır."""
        problems: list[str] = []
        payload = self._payload("PreToolUse", call)
        for done, label in await self._run(self.hooks.pre, call, payload):
            if done is None:
                problems.append(label)
            elif done.code == BLOCK_CODE:
                return HookOutcome(True, _reason(done), tuple(problems))
            elif done.code != 0:
                problems.append(f"{label}: çıkış kodu {done.code}")
            else:
                reason = _denial(done.stdout)
                if reason is not None:
                    return HookOutcome(True, reason, tuple(problems))
        return HookOutcome(problems=tuple(problems))

    async def post(self, call: ToolCall, result: ToolResult) -> HookOutcome:
        """Çağrı bittikten sonra; kancaların notları birleştirilir."""
        problems: list[str] = []
        notes: list[str] = []
        payload = self._payload("PostToolUse", call)
        payload["tool_response"] = {"content": result.content, "is_error": result.is_error}
        for done, label in await self._run(self.hooks.post, call, payload):
            if done is None:
                problems.append(label)
            elif done.code == BLOCK_CODE:
                notes.append(_reason(done))
            elif done.code != 0:
                problems.append(f"{label}: çıkış kodu {done.code}")
            elif note := _note(done.stdout):
                notes.append(note)
        return HookOutcome(message="\n".join(notes), problems=tuple(problems))


def _denial(stdout: str) -> str | None:
    """stdout'taki JSON karar engelliyorsa nedeni."""
    try:
        data: object = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    specific = json_field(data, "hookSpecificOutput")
    if json_field(specific, "permissionDecision") == "deny":
        reason = json_field(specific, "permissionDecisionReason")
        return _clip(str(reason)) if reason else "kanca reddetti"
    if json_field(data, "decision") in ("deny", "block"):
        reason = json_field(data, "reason")
        return _clip(str(reason)) if reason else "kanca reddetti"
    return None


def _note(stdout: str) -> str | None:
    try:
        data: object = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    extra = additional_context(stdout)
    if extra:
        return _clip(extra)
    reason = json_field(data, "reason")
    if json_field(data, "decision") == "block" and isinstance(reason, str) and reason:
        return _clip(reason)
    return None


def _clip(text: str) -> str:
    """A hook's text reaches the model and the session log: keep it bounded."""
    return text if len(text) <= MAX_HOOK_TEXT else text[:MAX_HOOK_TEXT].rstrip() + "…"
