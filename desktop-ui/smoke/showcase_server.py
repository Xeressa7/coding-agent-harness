"""Showcase server for smoke/screenshots.mjs: the real desktop service with a scripted model and
a small git project, so the window can be photographed with believable content.
Usage: python showcase_server.py BASE_FOLDER PORT TOKEN"""

import asyncio
import json
import shutil
import subprocess
import sys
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

base, port, token = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
shutil.rmtree(base, ignore_errors=True)
project = base / "ornek-proje"
project.mkdir(parents=True)

FILES = {
    "app.py": "def topla(a, b):\n    return a + b\n\n\nprint(topla(1, 2))\n",
    "README.md": "# Örnek proje\n\nKüçük bir deneme.\n",
    "AGENTS.md": (
        "# Proje talimatı\n\n- Testleri çalıştırmadan işi bitmiş sayma.\n- Türkçe yaz, kısa tut.\n"
    ),
    "src/util.py": "X = 1\n",
    ".memory/facts/mimari.md": (
        "---\ntitle: Mimari\nsummary: Katmanlar nasıl ayrılır\n---\n"
        "# Mimari\n\n- cli -> core\n- core -> llm\n\n`openhood` paketi.\n"
    ),
}
for name, text in FILES.items():
    path = project / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
GIT_USER = ["-c", "user.name=Deneme", "-c", "user.email=d@d"]
for command in (["init", "-q"], ["add", "."], [*GIT_USER, "commit", "-qm", "ilk"]):
    subprocess.run(["git", *command], cwd=project, check=True)


def call(name: str, **arguments: object) -> ToolCall:
    return ToolCall(
        id=f"{name}-{len(json.dumps(arguments))}", name=name, arguments=json.dumps(arguments)
    )


OLD = "def topla(a, b):\n    return a + b"
NEW = 'def topla(a, b):\n    """İki sayıyı toplar."""\n    return a + b'
ANSWER = (
    "Bitti. `app.py` içindeki **topla** fonksiyonuna açıklama ekledim:\n\n"
    "- docstring eklendi\n- davranış değişmedi\n\n```python\n" + NEW + "\n```"
)
SCRIPT = [
    AssistantMessage(
        text="Önce dosyaya bakıyorum.", tool_calls=(call("read_file", path="app.py"),)
    ),
    AssistantMessage(
        text="Fonksiyona bir açıklama ekleyeceğim.",
        tool_calls=(call("edit_file", path="app.py", old_text=OLD, new_text=NEW),),
    ),
    AssistantMessage(text=ANSWER),
]


async def no_models(provider: object) -> list[ModelInfo]:
    return []


def make(root: Path) -> ChatSession:
    return ChatSession(
        root=root,
        anatomy=get_preset("files"),
        provider=get_provider("chatgpt"),
        model="luna",
        effort=None,
        make_llm=lambda provider, model, effort: ScriptedLLM(SCRIPT),
        load_models=no_models,
        load_prompt=lambda anatomy: "talimat",
        sessions_dir=base / "logs" / root.name,
    )


async def main() -> None:
    service = DesktopService(
        make(project),
        lambda: make(project),
        make_session_in=make,
        settings_path=base / "ayar.toml",
    )
    await service.reload()
    config = uvicorn.Config(
        create_desktop_app(service, token), host="127.0.0.1", port=port, log_level="warning"
    )
    await uvicorn.Server(config).serve()
    await service.aclose()


asyncio.run(main())
