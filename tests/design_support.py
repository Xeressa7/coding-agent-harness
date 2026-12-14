"""Shared fixtures for the design_guide tests: a tiny project, a reactive fake model, a driver."""

import json
from collections.abc import Callable, Sequence
from pathlib import Path

from openhood.cli import copy
from openhood.core import design_checks as dc
from openhood.core.agent import Agent
from openhood.core.anatomy import get_preset
from openhood.core.events import Event, PermissionRequested, QuestionAsked
from openhood.core.permissions import PermissionManager
from openhood.messages import AssistantMessage, Message, ToolCall, ToolSpec

Step = AssistantMessage | Callable[[Sequence[Message]], AssistantMessage]


class ReactiveLLM:
    """A scripted model whose steps may look at the history (or the disk) before answering."""

    def __init__(self, steps: Sequence[Step]) -> None:
        self.steps = list(steps)
        self.received: list[tuple[Message, ...]] = []

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        self.received.append(tuple(history))
        if not self.steps:
            raise AssertionError(f"no scripted reply left (call {len(self.received)})")
        step = self.steps.pop(0)
        return step(history) if callable(step) else step


def call(name: str, call_id: str, /, **arguments: object) -> ToolCall:
    return ToolCall(id=call_id, name=name, arguments=json.dumps(arguments))


def say(text: str) -> AssistantMessage:
    return AssistantMessage(text=text)


def use(*calls: ToolCall) -> AssistantMessage:
    return AssistantMessage(tool_calls=tuple(calls))


def make_project(root: Path) -> Path:
    (root / "app").mkdir()
    (root / "docs").mkdir()
    (root / "README.md").write_text(
        "# Demo\n\nOpens one dongle at a time for the office.\n", encoding="utf-8"
    )
    (root / "docs" / "plan.md").write_text(
        "# Plan\n\nOne dongle open at a time.\n", encoding="utf-8"
    )
    (root / "pyproject.toml").write_text(
        '[project]\nname = "demo"\n[project.scripts]\ndemo = "app.core:main"\n', encoding="utf-8"
    )
    (root / "app" / "__init__.py").write_text("", encoding="utf-8")
    (root / "app" / "store.py").write_text(
        "class Store:\n    def save(self, key):\n        return key\n", encoding="utf-8"
    )
    (root / "app" / "core.py").write_text(
        "from app.store import Store\n\n\nclass Service:\n    def __init__(self):\n"
        "        self.store = Store()\n\n    def open(self, key):\n"
        "        return self.store.save(key)\n\n\ndef main():\n    Service().open('x')\n",
        encoding="utf-8",
    )
    return root


CARD = """HİKÂYE KARTI
Amaç: Ofiste tek dongle'ı sırayla açar (belge: README.md)
Kullanıcı: Ofis çalışanları (çıkarım: app/core.py)
Ana akış: `main` → `Service.open` → `Store.save` (çıkarım: app/core.py)
Kısıt: Aynı anda tek dongle (çıkarım: docs/plan.md)
Tür: web-service (çıkarım: pyproject.toml)
Kararlar:
- JSON dosyalarında durum — neden: bilinmiyor
Terimler:
- YDS — bilinmiyor
"""

READS = use(
    call("read_file", "r1", path="README.md"),
    call("read_file", "r2", path="docs/plan.md"),
    call("read_file", "r3", path="pyproject.toml"),
    call("read_file", "r4", path="app/core.py"),
)


def interview_questions() -> list[Step]:
    """A bad question, then the five topics the card leaves open, then the end marker."""
    return [
        use(call("ask_user", "q0", question="Neden JSON?", options=["a"])),
        use(
            call(
                "ask_user",
                "q1",
                question="[paydaş] `app/core.py` çalışanları gösteriyor; asıl okur kim?",
                options=["Sahip", "Yeni geliştirici"],
            ),
            call(
                "ask_user",
                "q2",
                question="[kalite] `Service.open` kaç sn sürmeli?",
                options=["30 sn", "90 sn"],
            ),
            call(
                "ask_user",
                "q3",
                question="[kısıt] `docs/plan.md` tek dongle diyor; başka kısıt var mı?",
                options=["Yok", "Süre", "Lisans"],
            ),
        ),
        use(
            call(
                "ask_user",
                "q4",
                question="[karar] `app/store.py` durumu dosyada tutuyor; neden?",
                options=["Tek süreç", "Bağımlılık azlığı"],
            ),
            call(
                "ask_user",
                "q5",
                question="[terim] `YDS` kodda geçiyor ama açılımı yok; ne demek?",
                options=["Yapı Denetim Sistemi", "Başka"],
            ),
        ),
        say("GÖRÜŞME BİTTİ"),
    ]


def complete(doc: str) -> str:
    """What a minimal honest model does: open questions for placeholders, the two tables."""
    doc = doc.replace("(doldur)", "Açık soru: yazılacak?")
    adr = "| Bağlam | Karar | Durum | Sonuçlar | Elenen alternatifler |\n|---|---|---|---|---|\n"
    adr += "| Durum dosyada | JSON | kabul | Açık soru: Sonuç ne? | Açık soru: Elenenler? |\n"
    quality = "| Kalite | Kaynak/Uyaran | Ortam | Yanıt | Ölçü |\n|---|---|---|---|---|\n"
    quality += "| Giriş | Kullanıcı | Normal | Girer | Açık soru: Ölçü nedir? |\n"
    doc = doc.replace("## 9. Mimari kararlar\n", f"## 9. Mimari kararlar\n\n{adr}\n", 1)
    doc = doc.replace(
        "## 10. Kalite gereksinimleri\n", f"## 10. Kalite gereksinimleri\n\n{quality}\n", 1
    )
    return dc.fill_empty(doc)[0]


READ_DOC = use(call("read_file", "rd", path=dc.DOC))


def fill_step(root: Path, opens: int = 8) -> Callable[[Sequence[Message]], AssistantMessage]:
    """The model fills the skeleton: placeholders and empty sections become open questions."""

    def step(history: Sequence[Message]) -> AssistantMessage:
        path = root / dc.DOC
        doc = complete(path.read_text(encoding="utf-8"))
        extra = "\n".join(f"Açık soru: Soru {i}?" for i in range(opens))
        doc = doc.replace("## 1. Giriş ve hedefler\n", f"## 1. Giriş ve hedefler\n\n{extra}\n", 1)
        return use(call("write_file", "w1", path=dc.DOC, content=doc))

    return step


def agent_for(
    root: Path,
    llm: ReactiveLLM,
    anatomy: str = "bash+design_guide",
    *,
    unattended: bool = True,
    max_steps: int = 60,
    **kwargs: object,
) -> Agent:
    preset = get_preset(anatomy)
    tools = preset.tool_registry(root)
    agent = Agent(
        llm,
        tools,
        "talimat",
        permissions=PermissionManager(root, tools),
        anatomy=preset,
        root=root,
        max_steps=max_steps,
        design_texts=copy.DESIGN_TEXTS,
        **kwargs,  # type: ignore[arg-type]
    )
    agent.unattended = unattended
    return agent


async def drive(
    agent: Agent,
    task: str,
    answers: Sequence[str | None] = (),
    events: list[Event] | None = None,
) -> list[Event]:
    """Runs a task like a front end: permissions allowed, questions answered from `answers`."""
    pending = list(answers)
    events = [] if events is None else events
    stream = agent.run(task)
    send: bool | str | None = None
    try:
        while True:
            event = await stream.asend(send)
            events.append(event)
            send = None
            if isinstance(event, PermissionRequested):
                send = True
            elif isinstance(event, QuestionAsked):
                send = pending.pop(0) if pending else None
    except StopAsyncIteration:
        pass
    return events
