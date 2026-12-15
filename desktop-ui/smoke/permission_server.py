"""Test server for smoke/permission.mjs: the real desktop service with a scripted model that asks
to write a file, so the window's permission card can be driven for real.
Usage: python permission_server.py PORT TOKEN   (prints the project folder on its first line)"""

import asyncio
import json
import sys
import tempfile
from pathlib import Path

import uvicorn

from openhood.cli.commands import ChatSession
from openhood.cli.desktop.api import create_desktop_app
from openhood.cli.desktop.service import DesktopService
from openhood.core.anatomy import get_preset
from openhood.llm.base import ModelInfo
from openhood.llm.providers import get_provider
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage, ToolCall

port, token = int(sys.argv[1]), sys.argv[2]
root = Path(tempfile.mkdtemp())
call = ToolCall(
    id="c1", name="write_file", arguments=json.dumps({"path": "not.txt", "content": "merhaba"})
)


async def no_models(provider: object) -> list[ModelInfo]:
    return []


def session() -> ChatSession:
    return ChatSession(
        root=root,
        anatomy=get_preset("files"),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=lambda provider, model, effort: ScriptedLLM(
            [AssistantMessage(tool_calls=(call,)), AssistantMessage(text="Dosyayı yazdım.")]
        ),
        load_models=no_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=root.with_name(root.name + "-logs"),
    )


async def main() -> None:
    service = DesktopService(session(), session)
    await service.reload()
    print(root, flush=True)
    server = uvicorn.Server(
        uvicorn.Config(
            create_desktop_app(service, token), host="127.0.0.1", port=port, log_level="warning"
        )
    )
    await server.serve()
    await service.aclose()


asyncio.run(main())
