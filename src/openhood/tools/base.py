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

from abc import ABC, abstractmethod
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ValidationError

from openhood.messages import ToolCall, ToolResult, ToolSpec

# Aracın ne tür iş yaptığı; izin kuralı ve zaman çizelgesindeki şeridi bundan çıkar.
ToolCategory = Literal["read", "search", "write", "exec", "network", "plan", "other"]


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


def resolve_inside(root: Path, raw: str) -> Path:
    """Modelin verdiği yolu çalışma dizinine göre çözer; dışarı çıkıyorsa reddeder.

    Asıl izin katmanı core/permissions.py'dedir; bu, araçların kendi emniyet kemeri.
    """
    path = (root / raw).resolve()
    if not OUTSIDE_ROOT_ALLOWED.get() and not path.is_relative_to(root):
        raise ToolError(f"{raw}: outside the working directory.")
    return path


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

    def spec(self) -> ToolSpec:
        """Aracın modele tanıtımı: ad, açıklama, girdilerin JSON Schema'sı."""
        return ToolSpec(
            name=self.name,
            description=self.description,
            parameters=slim_schema(self.params_model.model_json_schema()),
        )


class ToolRegistry:
    """Araçları adlarıyla tutar; modelin isteğini doğru araca yönlendirir."""

    def __init__(self, tools: list[Tool[Any]]) -> None:
        self._tools = {tool.name: tool for tool in tools}

    def specs(self) -> list[ToolSpec]:
        return [tool.spec() for tool in self._tools.values()]

    def get(self, name: str) -> Tool[Any] | None:
        return self._tools.get(name)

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
    """The JSON Schema the model sees: no `title` noise, `X | None` as an optional X."""
    return _slim(schema)


def _slim(node: Any, *, in_properties: bool = False) -> Any:
    if isinstance(node, list):
        return [_slim(item) for item in node]  # pyright: ignore[reportUnknownVariableType]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():  # pyright: ignore[reportUnknownVariableType]
        if key == "title" and not in_properties and isinstance(value, str):
            continue  # a schema keyword, not a property that happens to be called "title"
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


def validation_message(model: type[BaseModel], error: ValidationError) -> str:
    """One clean line per problem: no pydantic URLs, no echo of the whole input."""
    parts: list[str] = []
    for item in error.errors(include_url=False):
        loc = tuple(item["loc"])
        name = ".".join(str(p) for p in loc)
        kind = item["type"]
        if kind == "json_invalid":
            parts.append("arguments are not valid JSON")
        elif kind == "missing":
            parts.append(f"`{name}`: required")
        elif kind == "extra_forbidden":
            parts.append(f"`{name}`: unknown parameter")
        elif kind == "value_error" or not loc:
            parts.append(str(item["msg"]).removeprefix("Value error, "))
        else:
            parts.append(f"`{name}`: expected {_expected(model, loc)}, got {_shown(item['input'])}")
    return "Invalid arguments: " + "; ".join(parts)


def _shown(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 40 else text[:39] + "…"


def count_lines(text: str) -> int:
    return len(text.splitlines())


def short(text: str, limit: int = 80) -> str:
    """Tek satıra indirip kısaltır (zaman çizelgesi etiketleri için)."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
