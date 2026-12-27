"""Tool arayüzü ve ToolRegistry.

Her aracın adı, açıklaması, girdi şeması (Pydantic modelinden üretilen JSON
Schema) ve çalıştırma fonksiyonu vardır. Kayıt defteri araçları tutar,
şemalarını modele sunar ve çağrıyı doğru araca yönlendirir. Araç hatası
istisna olarak fırlamaz; hata mesajı araç sonucu olarak modele döner.

Telemetri için her araç kendini insan diliyle de anlatır: `category` (okuma,
yazma, komut...), `describe()` (ne yapacak: "README.md · satır 1–40") ve
sonucun özeti (`ToolOutput.summary`: "40 satır"). Bunlar modele gitmez;
olaylara yazılır, zaman çizelgesi ve ekranlar onları gösterir.
"""

import contextlib
import difflib
import json
import os
import stat
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal, cast

from pydantic import AliasChoices, BaseModel, ConfigDict, ValidationError

from openhood.environments.jobs import JobTable
from openhood.messages import ToolCall, ToolResult, ToolSpec

if TYPE_CHECKING:
    from openhood.environments.subagents import SubagentTable
    from openhood.tools.subagent_progress import PartFeed

# Aracın ne tür iş yaptığı; izin kuralı ve zaman çizelgesindeki şeridi bundan çıkar.
ToolCategory = Literal["read", "search", "write", "exec", "network", "plan", "other"]


def write_text_atomic(path: Path, text: str) -> None:
    """Writes through a sibling temp file, then renames: a crash never leaves half a file.

    An existing file keeps its mode; a new file gets the interpreter default (0666 & umask).
    `newline=""` keeps the bytes the model wrote (no silent \\r\\n on Windows). The caller
    hands a resolved path (`resolve_inside`), so replacing lands on the real target.
    """
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        if path.exists():
            mode = stat.S_IMODE(path.stat().st_mode)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            descriptor = os.open(temporary, flags, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
                fchmod = getattr(os, "fchmod", None)
                if fchmod is not None:
                    with contextlib.suppress(OSError):  # a file system without modes
                        fchmod(handle.fileno(), mode)
                else:  # Windows: no fchmod, set the mode on the temp path before writing
                    with contextlib.suppress(OSError):
                        os.chmod(temporary, mode)
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
        else:
            with temporary.open("x", encoding="utf-8", newline="") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


class ToolError(Exception):
    """Aracın modele açıklamak istediği beklenen hata (dosya yok, yol izinsiz...)."""


@dataclass(frozen=True)
class ToolOutput:
    """Aracın döndüğü: modele giden metin + yalnız kayda giden özet ve ölçümler."""

    content: str
    summary: str = ""
    details: dict[str, Any] = field(default_factory=lambda: {})


@dataclass(frozen=True)
class ToolOutcome:
    """Bir çağrının bütün sonucu: modele giden ToolResult ve telemetri."""

    result: ToolResult
    summary: str = ""
    details: dict[str, Any] = field(default_factory=lambda: {})


# Set by the agent while a tool runs in bypassPermissions mode: paths may leave the root.
OUTSIDE_ROOT_ALLOWED: ContextVar[bool] = ContextVar("outside_root_allowed", default=False)


# Credential files and folders in the user's home: no file tool reads or writes them (bash
# cannot be stopped). Paths are relative to the home folder.
_CREDENTIAL_FILES = (
    ".openhood/auth.json",
    ".openhood/chatgpt.json",
    ".claude/.credentials.json",
    ".netrc",
    "_netrc",
    ".pgpass",
    ".git-credentials",
    ".npmrc",
    ".pypirc",
    ".docker/config.json",
    ".config/gh/hosts.yml",
    ".config/gcloud/credentials.db",
    ".config/gcloud/application_default_credentials.json",
)
_CREDENTIAL_DIRS = (".ssh", ".aws", ".gnupg", ".kube", ".azure")


def credential_files() -> frozenset[Path]:
    home = Path.home()
    return frozenset((home / name).resolve() for name in _CREDENTIAL_FILES)


def credential_dirs() -> frozenset[Path]:
    home = Path.home()
    return frozenset((home / name).resolve() for name in _CREDENTIAL_DIRS)


def is_credential_path(path: Path) -> bool:
    """True for a known credential file or anything inside a known credential folder."""
    resolved = path.resolve()
    return resolved in credential_files() or any(
        resolved.is_relative_to(folder) for folder in credential_dirs()
    )


_SECRET_DIRS = frozenset({".ssh", ".gnupg", ".aws", ".kube", ".docker"})
_SECRET_NAMES = frozenset({".env", ".netrc", ".npmrc", ".pypirc", "auth.json", "chatgpt.json"})
_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
_SECRET_PREFIXES = ("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", ".env.")


def is_secret(path: Path) -> bool:
    """Keys, tokens and environment files: the window's preview never shows them and a crew
    worker never writes them (core/permissions.py)."""
    name = path.name.casefold()
    return (
        path.resolve() in credential_files()
        or any(part.casefold() in _SECRET_DIRS for part in path.parts)
        or name in _SECRET_NAMES
        or name.endswith(_SECRET_SUFFIXES)
        or name.startswith(_SECRET_PREFIXES)
    ) and not name.endswith((".pub", ".example", ".sample", ".template"))


def resolve_inside(root: Path, raw: str, *, follow_link: bool = True) -> Path:
    """Modelin verdiği yolu çalışma dizinine göre çözer; dışarı çıkıyorsa reddeder.

    follow_link=False keeps the last path component unresolved: a symlink stays the link
    (delete_file removes the link, not its target); the folder holding it is still resolved.

    Asıl izin katmanı core/permissions.py'dedir; bu, araçların kendi emniyet kemeri.
    """
    joined = root / raw
    if not follow_link and joined.name not in ("", ".", ".."):
        path = joined.parent.resolve() / joined.name
    else:
        path = joined.resolve()
    if not OUTSIDE_ROOT_ALLOWED.get() and not path.is_relative_to(root):
        raise ToolError(f"{raw}: outside the working directory.")
    if is_credential_path(path):
        raise ToolError(f"{raw}: a credentials file; the file tools do not open it.")
    return path


def split_lines(text: str) -> list[str]:
    """Lines of `text`: only \n separates them (not \x0c, \x85 or \u2028, which splitlines()
    also splits on), a trailing \r is dropped, and a final newline adds no empty line. This
    is how ripgrep numbers lines, so every tool agrees on line numbers."""
    if not text:
        return []
    parts = text.split("\n")
    if parts[-1] == "":
        parts.pop()
    return [part[:-1] if part.endswith("\r") else part for part in parts]


class StrictParams(BaseModel):
    """Base of every tool's parameters: an unknown parameter is an error, not silently ignored.

    `unknown_hints` maps a name models tend to use (from other harnesses) to what to use here."""

    model_config = ConfigDict(extra="forbid")
    unknown_hints: ClassVar[dict[str, str]] = {}


class Tool[P: BaseModel](ABC):
    """Bir araç: adı, modele açıklaması, girdi modeli ve çalıştırma fonksiyonu."""

    name: str
    description: str
    params_model: type[P]
    category: ToolCategory = "other"
    # False: the tool changes state even though it only reads (a job's output cursor), so the
    # agent never runs it in parallel with other calls.
    parallel_safe: bool = True

    @abstractmethod
    async def run(self, params: P) -> str | ToolOutput:
        """Aracı çalıştırır, modele gidecek metni döner. Beklenen hatada ToolError fırlatır."""

    def describe(self, params: P) -> str:
        """Çağrının insan diliyle kısa anlatımı (ör. "README.md · satır 1–40")."""
        return ""

    def precheck(self, params: P) -> str | None:
        """Side-effect-free check of what `run` would refuse up front (a file never read, a path
        that is missing). The agent asks it before it asks for permission: a message here goes
        to the model as the tool error and the user is never asked. None: nothing to report."""
        return None

    def needs_no_question(self, params: P) -> bool:
        """True when this very call is covered by a choice the user already made (the crew)."""
        return False

    def is_waiting(self, params: P) -> bool:
        """True while repeating this very call is the way to wait, not a loop."""
        return False

    def spec(self) -> ToolSpec:
        """Aracın modele tanıtımı: ad, açıklama, girdilerin JSON Schema'sı."""
        return ToolSpec(
            name=self.name,
            description=self.description,
            parameters=slim_schema(self.params_model.model_json_schema()),
        )


# Id of the tool call being run, for a tool that reports on it while it works.
CALL_ID: ContextVar[str] = ContextVar("CALL_ID", default="")


class ToolRegistry:
    """Araçları adlarıyla tutar; modelin isteğini doğru araca yönlendirir."""

    def __init__(
        self,
        tools: list[Tool[Any]],
        shutdown: Callable[[], None] | None = None,
        jobs: JobTable | None = None,
        parts: "PartFeed | None" = None,
        subagents: "SubagentTable | None" = None,
    ) -> None:
        self._tools = {tool.name: tool for tool in tools}
        self._shutdown = shutdown
        self.jobs = jobs  # the environment's background jobs, for a front end that lists them
        self.parts = parts  # sub-agent progress; None without the delegation tools
        self.subagents = subagents  # the children themselves; None without the tools

    def shutdown(self) -> None:
        """Stops what these tools started (running commands, background jobs) and nothing else:
        other registries in the same process keep theirs."""
        if self._shutdown is not None:
            self._shutdown()

    def specs(self) -> list[ToolSpec]:
        return [tool.spec() for tool in self._tools.values()]

    def get(self, name: str) -> Tool[Any] | None:
        return self._tools.get(name)

    def writers(self) -> list[str]:
        """Names of the tools that change files."""
        return [name for name, tool in self._tools.items() if tool.category == "write"]

    def needs_no_question(self, call: ToolCall) -> bool:
        """See `Tool.needs_no_question`; False when the call cannot be read."""
        read = self._read(call)
        return read is not None and read[0].needs_no_question(read[1])

    def is_waiting(self, call: ToolCall) -> bool:
        """See `Tool.is_waiting`; False when the call cannot be read."""
        read = self._read(call)
        return read is not None and read[0].is_waiting(read[1])

    def _read(self, call: ToolCall) -> tuple[Tool[Any], BaseModel] | None:
        tool = self._tools.get(call.name)
        if tool is None:
            return None
        try:
            return tool, tool.params_model.model_validate_json(call.arguments)
        except ValidationError:
            return None

    def describe(self, call: ToolCall) -> tuple[ToolCategory | None, str]:
        """Çağrının kategorisi ve kısa anlatımı; argüman bozuksa anlatım boş kalır."""
        tool = self._tools.get(call.name)
        if tool is None:
            return None, ""
        try:
            params = tool.params_model.model_validate_json(call.arguments)
        except ValidationError:
            return tool.category, ""
        return tool.category, tool.describe(params)

    def precheck(self, call: ToolCall) -> str | None:
        """The error `execute` would return before running the tool (invalid arguments, a
        failed `Tool.precheck`), or None. Unknown tools are left to `execute`."""
        tool = self._tools.get(call.name)
        if tool is None:
            return None
        try:
            params = tool.params_model.model_validate_json(call.arguments)
        except ValidationError as e:
            return validation_message(tool.params_model, e)
        if unknown := _unknown_parameters(tool.params_model, call.arguments):
            return _unknown_message(tool.params_model, unknown)
        try:
            return tool.precheck(params)
        except ToolError as e:
            return str(e)
        except Exception:  # an odd argument (NUL byte): `execute` reports it, as before
            return None

    async def call(self, call: ToolCall) -> ToolResult:
        """İsteği çalıştırır. Ne olursa olsun bir ToolResult döner, istisna fırlatmaz."""
        return (await self.execute(call)).result

    async def execute(self, call: ToolCall) -> ToolOutcome:
        """`call` ile aynı, ayrıca özet ve ölçümleri döner."""
        tool = self._tools.get(call.name)
        if tool is None:
            known = ", ".join(sorted(self._tools))
            return _error(call, f"No tool named '{call.name}'. Available: {known}")
        try:
            params = tool.params_model.model_validate_json(call.arguments)
        except ValidationError as e:
            return _error(call, validation_message(tool.params_model, e))
        if unknown := _unknown_parameters(tool.params_model, call.arguments):
            return _error(call, _unknown_message(tool.params_model, unknown))
        CALL_ID.set(call.id)
        try:
            output = await tool.run(params)
        except ToolError as e:
            return _error(call, str(e))
        except Exception as e:
            # Beklenmeyen hata da modele döner; döngü çökmez, model başka yol dener.
            return _error(call, f"Tool failed unexpectedly: {type(e).__name__}: {e}")
        if isinstance(output, str):
            output = ToolOutput(output)
        return ToolOutcome(
            result=ToolResult(tool_call_id=call.id, content=output.content),
            summary=output.summary,
            details=output.details,
        )


def _error(call: ToolCall, message: str) -> ToolOutcome:
    first_line = message.splitlines()[0] if message else ""
    return ToolOutcome(
        result=ToolResult(tool_call_id=call.id, content=message, is_error=True),
        summary=first_line[:120],
    )


# ----------------------------------------------------------------------- schema and errors


def slim_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """The JSON Schema the model sees: no `title` noise, `X | None` as an optional X, nested
    models inlined (no `$defs`/`$ref`: strict providers choke on them)."""
    defs = cast(dict[str, Any], schema.get("$defs", {}))
    flat = _inline(schema, defs, ())
    if isinstance(flat, dict) and "$defs" in flat and "$ref" not in json.dumps(flat):
        del flat["$defs"]
    return _slim(flat)


def _inline(node: Any, defs: dict[str, Any], stack: tuple[str, ...]) -> Any:
    if isinstance(node, list):
        return [_inline(item, defs, stack) for item in cast(list[Any], node)]
    if not isinstance(node, dict):
        return node
    node = cast(dict[str, Any], node)
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        name = ref.removeprefix("#/$defs/")
        if name in defs and name not in stack:  # a recursive model keeps its $ref
            rest = {k: v for k, v in node.items() if k != "$ref"}
            return {**_inline(defs[name], defs, (*stack, name)), **_inline(rest, defs, stack)}
    return {
        key: value if key == "$defs" else _inline(value, defs, stack) for key, value in node.items()
    }


def _slim(node: Any, *, in_properties: bool = False) -> Any:
    if isinstance(node, list):
        return [_slim(item) for item in node]  # pyright: ignore[reportUnknownVariableType]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():  # pyright: ignore[reportUnknownVariableType]
        if key == "title" and not in_properties and isinstance(value, str):
            continue  # a schema keyword, not a property that happens to be called "title"
        if key == "additionalProperties" and value is False and not in_properties:
            continue  # unknown parameters are rejected with a hint at validation, not in the spec
        out[key] = _slim(value, in_properties=key in ("properties", "$defs"))
    options: Any = out.get("anyOf")
    if isinstance(options, list) and len(cast(list[Any], options)) == 2:
        kinds = [o for o in cast(list[Any], options) if o != {"type": "null"}]
        if len(kinds) == 1 and isinstance(kinds[0], dict) and out.get("default", 0) is None:
            del out["anyOf"]
            del out["default"]  # optional because it is not in `required`
            out = {**cast(dict[str, Any], kinds[0]), **out}
    return out


@cache
def _properties(model: type[BaseModel]) -> dict[str, Any]:
    return slim_schema(model.model_json_schema()).get("properties", {})


def _expected(model: type[BaseModel], loc: tuple[int | str, ...]) -> str:
    """What the parameter wants, from the slim schema: "integer >= 1", "one of a, b"."""
    prop = _properties(model).get(str(loc[0])) if len(loc) == 1 else None
    if not isinstance(prop, dict):
        return "a valid value"
    prop = cast(dict[str, Any], prop)
    if "enum" in prop:
        return "one of " + ", ".join(str(v) for v in prop["enum"])
    kind = {
        "integer": "integer",
        "number": "number",
        "string": "string",
        "boolean": "boolean",
        "array": "list",
        "object": "object",
    }.get(str(prop.get("type")), "a valid value")
    low, high = prop.get("minimum"), prop.get("maximum")
    if low is not None and high is not None:
        return f"{kind} between {low} and {high}"
    if low is not None:
        return f"{kind} >= {low}"
    if high is not None:
        return f"{kind} <= {high}"
    if kind == "string" and prop.get("minLength"):
        return "non-empty string"
    return kind


@cache
def _known_names(model: type[BaseModel]) -> frozenset[str]:
    """Parameter names a call may use: field names and validation aliases."""
    names: set[str] = set()
    for name, info in model.model_fields.items():
        names.add(name)
        alias = info.validation_alias
        if isinstance(alias, str):
            names.add(alias)
        elif isinstance(alias, AliasChoices):
            names.update(c for c in alias.choices if isinstance(c, str))
    return frozenset(names)


def _unknown_part(model: type[BaseModel], name: str) -> str:
    hints: dict[str, str] = getattr(model, "unknown_hints", {})
    hint = hints.get(name)
    if hint is None:
        close = difflib.get_close_matches(name, sorted(_known_names(model)), n=1, cutoff=0.6)
        hint = f"did you mean `{close[0]}`?" if close else ""
    return f"`{name}`: unknown parameter" + (f"; {hint}" if hint else "")


def _unknown_message(model: type[BaseModel], names: list[str]) -> str:
    parts = [_unknown_part(model, name) for name in names]
    valid = ", ".join(sorted(_known_names(model)))
    return "Invalid arguments: " + "; ".join(parts) + f". Valid parameters: {valid}."


def _unknown_parameters(model: type[BaseModel], arguments: str) -> list[str]:
    """Names in the call that the model class does not know, for a class that does not forbid
    extras itself (pydantic already rejects them where it does)."""
    if model.model_config.get("extra") == "forbid":
        return []
    try:
        data = json.loads(arguments)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    known = _known_names(model)
    return [str(key) for key in cast(dict[Any, Any], data) if key not in known]


def validation_message(model: type[BaseModel], error: ValidationError) -> str:
    """One clean line per problem: no pydantic URLs, no echo of the whole input."""
    parts: list[str] = []
    unknown: list[str] = []
    for item in error.errors(include_url=False):
        loc = tuple(item["loc"])
        name = ".".join(str(p) for p in loc)
        kind = item["type"]
        if kind == "json_invalid":
            parts.append("arguments are not valid JSON")
        elif kind == "missing":
            parts.append(f"`{name}`: required")
        elif kind == "extra_forbidden":
            if len(loc) == 1:
                unknown.append(name)
            else:
                parts.append(f"`{name}`: unknown parameter")
        elif kind == "value_error" or not loc:
            parts.append(str(item["msg"]).removeprefix("Value error, "))
        else:
            parts.append(f"`{name}`: expected {_expected(model, loc)}, got {_shown(item['input'])}")
    message = "Invalid arguments: " + "; ".join(parts)
    if unknown:
        extra = _unknown_message(model, unknown).removeprefix("Invalid arguments: ")
        message = f"{message}; {extra}" if parts else f"Invalid arguments: {extra}"
    return message


def _shown(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 40 else text[:39] + "…"


def count_lines(text: str) -> int:
    return len(split_lines(text))


def short(text: str, limit: int = 80) -> str:
    """Tek satıra indirip kısaltır (zaman çizelgesi etiketleri için)."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
