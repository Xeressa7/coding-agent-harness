"""Tool schemas the model sees (slim) and the validation errors it reads (one clean line)."""

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, Field

from openhood.core.anatomy import get_preset
from openhood.llm import anthropic_messages, chat_completions, responses
from openhood.messages import ToolCall, ToolSpec, UserMessage
from openhood.tools.base import Tool, ToolOutput, ToolRegistry, slim_schema
from openhood.tools.read_file import ReadFile

pytestmark = pytest.mark.anyio


def all_keys(node: Any) -> set[str]:
    """Every key used as a schema keyword (property names excluded)."""
    found: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():  # pyright: ignore[reportUnknownVariableType]
            found.add(str(key))  # pyright: ignore[reportUnknownArgumentType]
            if key == "properties" and isinstance(value, dict):
                for sub in value.values():  # pyright: ignore[reportUnknownVariableType]
                    found |= all_keys(sub)
            else:
                found |= all_keys(value)
    elif isinstance(node, list):
        for item in node:  # pyright: ignore[reportUnknownVariableType]
            found |= all_keys(item)
    return found


def every_spec(root: Path) -> list[ToolSpec]:
    names = ("files", "bash", "full")
    specs = {s.name: s for n in names for s in get_preset(n).tool_registry(root).specs()}
    return list(specs.values())


# --- schema -----------------------------------------------------------------------------------


def test_no_titles_and_no_null_unions_in_any_real_tool_schema(tmp_path: Path) -> None:
    specs = every_spec(tmp_path)

    assert {s.name for s in specs} >= {"read_file", "edit_file", "search", "bash", "update_plan"}
    for spec in specs:
        keys = all_keys(spec.parameters)
        assert "title" not in keys, spec.name
        assert '"type": "null"' not in json.dumps(spec.parameters), spec.name
        assert spec.parameters["type"] == "object"


def test_optional_none_fields_become_plain_optional_properties(tmp_path: Path) -> None:
    schema = ReadFile(tmp_path).spec().parameters

    assert schema["required"] == ["path"]
    start = schema["properties"]["start_line"]
    assert start == {"description": "First line (starts at 1)", "minimum": 1, "type": "integer"}


class Mixed(BaseModel):
    title: str = Field(description="a property that is called title")
    note: str | None = Field(default=None, description="optional text")
    count: int | None = Field(default=5, description="nullable with a real default")
    must: int | None = Field(description="required but nullable")


def test_property_named_title_survives_and_only_null_default_unions_are_simplified() -> None:
    schema = slim_schema(Mixed.model_json_schema())
    props = schema["properties"]

    assert "title" in props and props["title"] == {
        "description": "a property that is called title",
        "type": "string",
    }
    assert props["note"] == {"description": "optional text", "type": "string"}
    assert "anyOf" in props["count"] and "anyOf" in props["must"]  # not "optional with null"
    assert schema["required"] == ["title", "must"]
    assert "title" not in {k for k in schema if k != "properties"}


def test_nested_models_lose_their_titles_too(tmp_path: Path) -> None:
    spec = get_preset("files").tool_registry(tmp_path).get("update_plan")
    assert spec is not None
    schema = spec.spec().parameters

    assert "title" not in all_keys(schema)
    assert "$defs" not in schema and "$ref" not in json.dumps(schema)  # nested model inlined
    assert set(schema["properties"]["steps"]["items"]["properties"]) == {"step", "status"}


def test_schemas_are_much_smaller_than_the_raw_pydantic_ones(tmp_path: Path) -> None:
    registry = get_preset("bash").tool_registry(tmp_path)
    raw = sum(
        len(json.dumps(t.params_model.model_json_schema()))  # pyright: ignore[reportUnknownMemberType]
        for t in (registry.get(s.name) for s in registry.specs())
        if t is not None
    )
    slim = sum(len(json.dumps(s.parameters)) for s in registry.specs())

    assert slim < raw * 0.9


# --- provider adapters still take the slim schema -------------------------------------------------


def test_every_adapter_builds_a_request_from_the_slim_schemas(tmp_path: Path) -> None:
    specs = every_spec(tmp_path)
    history = [UserMessage(text="hi")]

    chat = chat_completions.build_request("m", history, specs)
    resp = responses.build_request("m", history, specs)
    claude = anthropic_messages.build_request("claude-haiku-4-5", history, specs)

    by_name = {s.name: s.parameters for s in specs}
    chat_tools = {t["function"]["name"]: t["function"]["parameters"] for t in chat["tools"]}
    claude_tools = {t["name"]: t["input_schema"] for t in claude["tools"]}
    resp_tools = {t["name"]: t["parameters"] for t in _flat(resp["tools"])}
    assert chat_tools == claude_tools == resp_tools == by_name
    for body in (chat, resp, claude):
        json.dumps(body)  # serializable as is


def _flat(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for tool in tools:
        out.extend(tool["tools"] if tool.get("type") == "namespace" else [tool])
    return out


# --- validation errors ------------------------------------------------------------------------


class Echo(Tool[Mixed]):
    name = "echo"
    description = "test tool"
    params_model = Mixed

    async def run(self, params: Mixed) -> ToolOutput:
        return ToolOutput("ok")


def call(name: str, arguments: str) -> ToolCall:
    return ToolCall(id="c", name=name, arguments=arguments)


async def read_error(tmp_path: Path, arguments: str) -> str:
    result = await ToolRegistry([ReadFile(tmp_path)]).call(call("read_file", arguments))
    assert result.is_error
    return result.content


async def test_a_wrong_type_names_the_field_the_expectation_and_the_bad_value(
    tmp_path: Path,
) -> None:
    message = await read_error(tmp_path, '{"path": "a.txt", "start_line": "abc"}')

    assert message == "Invalid arguments: `start_line`: expected integer >= 1, got 'abc'"


async def test_a_value_below_the_minimum(tmp_path: Path) -> None:
    message = await read_error(tmp_path, '{"path": "a.txt", "start_line": 0}')

    assert message == "Invalid arguments: `start_line`: expected integer >= 1, got 0"


async def test_a_missing_field_does_not_echo_the_input(tmp_path: Path) -> None:
    registry = ToolRegistry([get_preset("files").tool_registry(tmp_path).get("edit_file")])  # type: ignore[list-item]
    big = "x" * 5000
    result = await registry.call(call("edit_file", json.dumps({"path": "a.py", "old_text": big})))

    assert result.content == "Invalid arguments: `new_text`: required"
    assert big not in result.content


async def test_there_is_no_url_and_no_pydantic_boilerplate(tmp_path: Path) -> None:
    message = await read_error(tmp_path, '{"path": 3, "start_line": "x"}')

    for noise in ("https://", "errors.pydantic.dev", "[type=", "input_value", "validation error"):
        assert noise not in message
    assert "\n" not in message
    assert message.count("; ") == 1  # one clause per problem, one line


async def test_broken_json_is_one_line(tmp_path: Path) -> None:
    assert (
        await read_error(tmp_path, '{"path": ') == "Invalid arguments: arguments are not valid JSON"
    )


async def test_a_literal_choice_lists_the_options(tmp_path: Path) -> None:
    registry = ToolRegistry([get_preset("files").tool_registry(tmp_path).get("search")])  # type: ignore[list-item]

    result = await registry.call(call("search", '{"pattern": "x", "output_mode": "everything"}'))

    assert result.content == (
        "Invalid arguments: `output_mode`: expected one of content, files_with_matches, count, "
        "got 'everything'"
    )


async def test_a_model_validator_message_is_kept_plain(tmp_path: Path) -> None:
    registry = get_preset("files").tool_registry(tmp_path)
    steps = [{"step": "a", "status": "in_progress"}, {"step": "b", "status": "in_progress"}]

    result = await registry.call(call("update_plan", json.dumps({"steps": steps})))

    assert result.content == "Invalid arguments: At most one step can be in_progress at a time."


async def test_unknown_tool_error_is_english(tmp_path: Path) -> None:
    result = await get_preset("files").tool_registry(tmp_path).call(call("sil", "{}"))

    assert result.content.startswith("No tool named 'sil'. Available: ")
