"""Shared fixtures for the design_guide tests: a tiny project, a reactive fake model, a driver."""

import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path

from openhood.cli import copy
from openhood.core import design_checks as dc
from openhood.core.agent import Agent
from openhood.core.anatomy import get_preset
from openhood.core.events import Event, PermissionRequested, QuestionAsked
from openhood.core.permissions import PermissionManager
from openhood.messages import AssistantMessage, Message, ToolCall, ToolSpec, UserMessage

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
Ana akış: Çalışan açma isteği verir, sistem sıradaki dongle'ı açar (çıkarım: app/core.py)
Kısıt: Aynı anda tek dongle (çıkarım: docs/plan.md)
Tür: web-service (çıkarım: pyproject.toml)
Kararlar:
- JSON dosyalarında durum — neden: bilinmiyor
Terimler:
- YDS — bilinmiyor
"""

SUMMARY = """PAKET ÖZETİ
Paket: app
Ne yapar: Ofiste tek dongle'ı sırayla açar ve durumu saklar.
Kavramlar: dongle; açma sırası; durum kaydı
Arayüz: main giriş işlevi; Service.open
Bağımlılık: yok
Okunan: app/core.py, app/store.py"""

READS = use(
    call("read_file", "r1", path="app/core.py"),
    call("read_file", "r2", path="app/store.py"),
)


def package_stage() -> list[Step]:
    """The read stage of the one package of `make_project`, then the card (see `CARD`)."""
    return [READS, say(SUMMARY), say(CARD)]


def interview_questions() -> list[Step]:
    """A bad question, then the five topics the card leaves open, then the end marker."""
    return [
        use(call("ask_user", "q0", question="Neden JSON?", options=["a"])),
        use(
            call(
                "ask_user",
                "q1",
                question="[paydaş] Panel çalışanları gösteriyor; asıl okur kim?",
                options=["Sahip", "Yeni geliştirici"],
            ),
            call(
                "ask_user",
                "q2",
                question="[kalite] Açılış kaç sn sürmeli?",
                options=["30 sn", "90 sn"],
            ),
            call(
                "ask_user",
                "q3",
                question="[kısıt] Plan belgesi tek dongle diyor; başka kısıt var mı?",
                options=["Yok", "Süre", "Lisans"],
            ),
        ),
        use(
            call(
                "ask_user",
                "q4",
                question="[karar] Depo durumu dosyada tutuyor; neden?",
                options=["Tek süreç", "Bağımlılık azlığı"],
            ),
            call(
                "ask_user",
                "q5",
                question="[terim] YDS kodda geçiyor ama açılımı yok; ne demek?",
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


SECTION_BLOCK = re.compile(r"<<<SECTION (?P<title>.+?)\n(?P<text>.*?)\nSECTION>>>", re.DOTALL)


def section_reply(prompt: str, opens: int = 8) -> str:
    """What a minimal honest model writes for a section job: placeholders and empty sections
    become open questions, the stakeholder, decision and quality tables are there; the ledger
    answers of a fold job are added as user-tagged lines. One `## title` part per section."""
    parts: list[str] = []
    answers = re.findall(r"answered «(.+?)» -> (\(kullanıcı #\d+, [\d-]+\))", prompt)
    for match in SECTION_BLOCK.finditer(prompt):
        title, text = match.group("title"), match.group("text")
        doc = complete(f"## {title}\n\n{text}\n")
        if title.startswith("1. "):
            extra = "\n".join(f"Açık soru: Soru {i}?" for i in range(opens))
            doc = doc.replace(f"## {title}\n", f"## {title}\n\n{extra}\n", 1)
        body = doc.split("\n", 1)[1].strip("\n")
        if answers:
            body = "\n".join(f"{a} {tag}" for a, tag in answers) + "\n\n" + body
        parts.append(f"## {title}\n\n{body}")
    assert parts, prompt[:200]
    return "\n\n".join(parts)


def section_step(opens: int = 8) -> Callable[[Sequence[Message]], AssistantMessage]:
    """One section job: the answer follows the prompt in the job's own history."""

    def step(history: Sequence[Message]) -> AssistantMessage:
        prompt = next(m.text for m in history if isinstance(m, UserMessage))
        return say(section_reply(prompt, opens))

    return step


def sections_count() -> int:
    """How many section jobs a first fill round has: one per section group."""
    template = (
        Path(__file__).resolve().parent.parent
        / "src/openhood/skills/architecture-docs/references/arc42-template.md"
    )
    from openhood.core.design_guide import _group_all

    titles = dc.doc_headings(template.read_text(encoding="utf-8"))
    return len(_group_all(titles))


def fill(opens: int = 8) -> list[Step]:
    """The scripted answers of every section job of the first fill round."""
    return [section_step(opens) for _ in range(sections_count())]


def agent_for(
    root: Path,
    llm: ReactiveLLM,
    anatomy: str = "bash+design_guide",
    *,
    unattended: bool = True,
    max_steps: int = 60,
    ask: bool = False,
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
    agent.design_parallel = 1  # jobs one after the other: the scripted steps keep their order
    agent.design_ask_next = ask  # the interview before the document (`/design --ask`)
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


def make_monorepo(root: Path, *, readme: str | None = None) -> Path:
    """A yapit-like monorepo: a FastAPI server and a React client, no README by default."""
    files: dict[str, str] = {
        "server/requirements.txt": "fastapi==0.1\nsqlalchemy>=2\ncelery\n",
        "server/app/__init__.py": "",
        "server/app/main.py": (
            "from fastapi import FastAPI\nfrom app.api import orders\n\napp = FastAPI()\n"
            "app.include_router(orders.router)\n"
        ),
        "server/app/models.py": (
            "from sqlalchemy.orm import DeclarativeBase\n\n\nclass Base(DeclarativeBase):\n"
            "    pass\n\n\nclass Order(Base):\n    id = 1\n\n\nclass Invoice(Base):\n    id = 2\n"
        ),
        "server/app/jobs.py": (
            "from celery import shared_task\n\n\n@shared_task\ndef nightly():\n    return 1\n"
        ),
        "server/app/api/__init__.py": "",
        "server/app/api/orders.py": (
            "from fastapi import APIRouter\nfrom app.services import orders as svc\n"
            "from app.models import Order\n\nrouter = APIRouter()\n\n\n"
            '@router.get("/orders")\ndef listing():\n    return svc.all_orders()\n\n\n'
            '@router.post("/orders")\ndef create():\n    return svc.create(Order())\n'
        ),
        "server/app/services/__init__.py": "",
        "server/app/services/orders.py": (
            "from app.models import Order\n\n\ndef all_orders():\n    return [Order()]\n\n\n"
            "def create(order):\n    return order\n"
        ),
        "server/scripts/seed.py": "from app.models import Order\n",
        "server/tests/test_orders.py": "def test_x():\n    pass\n",
        "client/package.json": (
            '{"name": "client", "dependencies": {"react": "18", "axios": "1"}}\n'
        ),
        "client/src/main.tsx": (
            "import { createRoot } from 'react-dom/client';\n"
            "import { Orders } from './pages/Orders';\n"
            "createRoot(document.body).render(Orders);\n"
        ),
        "client/src/pages/Orders.tsx": (
            "import { api } from '../lib/api';\nimport { Button } from '../components/Button';\n"
            "export const Orders = () => api + Button;\n"
        ),
        "client/src/lib/api.ts": "export const api = 'orders';\n",
        "client/src/components/Button.tsx": "export const Button = 'b';\n",
        "client/api/server.js": (
            "const express = require('express');\nconst app = express();\n"
            "app.get('/health', (req, res) => res.send('ok'));\n"
        ),
    }
    for index in range(6):  # enough modules that the biggest folder gets split
        files[f"server/app/api/mod{index}.py"] = (
            f"from app.services import orders\n\n\ndef handle{index}():\n    return orders\n"
        )
        files[f"server/app/services/job{index}.py"] = (
            f"from app.models import Order\n\n\ndef run{index}():\n    return Order\n"
        )
    for index in range(3):
        files[f"client/src/pages/Page{index}.tsx"] = (
            f"import {{ api }} from '../lib/api';\nexport const P{index} = api;\n"
        )
    if readme is not None:
        files["README.md"] = readme
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


MONOREPO_CARD = """HİKÂYE KARTI
Amaç: Siparişleri alır, faturalar ve takip eder (çıkarım: server/app/api/orders.py)
Kullanıcı: Sipariş çalışanları tarayıcıdan kullanır (çıkarım: client/src/main.tsx)
Ana akış: Çalışan siparişi girer, sunucu kaydeder ve fatura oluşturur (çıkarım: server/app/main.py)
Kısıt: Siparişler tek veritabanında tutulur (çıkarım: server/app/models.py)
Tür: full-stack (kod)
Kararlar:
- Sunucu ve istemci ayrı tutulur — neden: bilinmiyor
Terimler:
- Fatura — bilinmiyor
"""


class MonorepoModel:
    """A scripted model that answers each guide prompt by its stage; reads the start files."""

    def __init__(
        self,
        root: Path,
        *,
        card: str = MONOREPO_CARD,
        summary_does: str = "Sipariş işlerini yürütür.",
    ) -> None:
        self.root = root
        self.card = card
        self.summary_does = summary_does
        self.received: list[tuple[Message, ...]] = []
        self.summaries: list[str] = []

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        self.received.append(tuple(history))
        last = history[-1]
        prompt = next(
            (
                m.text
                for m in reversed(history)
                if isinstance(m, UserMessage) and "[design_guide" in m.text
            ),
            "",
        )
        if isinstance(last, UserMessage) and "[design_guide" in last.text:
            return self._on_prompt(last.text)
        if prompt.startswith("[design_guide S1/7 · read"):
            return self._summary(prompt)
        return say("tamam")

    def _on_prompt(self, text: str) -> AssistantMessage:
        if text.startswith("[design_guide S1/7 · read"):
            start = re.search(r"imports at the top: (.+)", text)
            files = [
                f.split(" (")[0].strip() for f in (start.group(1) if start else "").split("; ")
            ]
            return use(
                *(
                    call("read_file", f"r{len(self.summaries)}_{i}", path=f)
                    for i, f in enumerate(files[:2])
                )
            )
        if text.startswith("[design_guide S1/7 · story]"):
            return say(self.card)
        if text.startswith("[design_guide S4 · section"):
            return say(section_reply(text))
        return say("Rapor iletildi.")

    def _summary(self, prompt: str) -> AssistantMessage:
        name = re.search(r"Package \d+/\d+: (\S+) \(", prompt)
        package = name.group(1) if name else "?"
        self.summaries.append(package)
        return say(
            f"PAKET ÖZETİ\nPaket: {package}\nNe yapar: {self.summary_does}\n"
            f"Kavramlar: sipariş; fatura\nArayüz: uçlar\nBağımlılık: yok\nOkunan: -"
        )


WRONG_FLOW = """### 0.2 Ana akış tek resimde

```mermaid
sequenceDiagram
    participant app.api.routes
    participant app.store.db
    app.api.routes->>app.store.db: gizli
```

Akış bu. (çıkarım)
"""
FLOW_CARD = """HİKÂYE KARTI
Amaç: Faturaları keser (çıkarım: app/services/billing.py)
Kullanıcı: Muhasebe çalışanları (çıkarım: app/api/routes.py)
Ana akış: Çalışan isteği gönderir, sistem faturayı keser ve kaydeder (çıkarım: app/main.py)
Kısıt: Her fatura tek kayıt olarak saklanır (çıkarım: app/store/db.py)
Tür: web-service (kod)
"""


def make_flow_project(root: Path) -> Path:
    """An entry that imports an api module that imports a service that imports a store: real
    imports across four packages, every file long enough to count."""
    body = "\n".join(f"def f{i}():\n    return {i}" for i in range(24))
    files = {
        "pyproject.toml": '[project]\nname = "flow"\n[project.scripts]\nflow = "app.main:main"\n',
        "app/__init__.py": "",
        "app/main.py": "from app.api import routes\n\n\ndef main():\n    return routes\n\n" + body,
        "app/api/__init__.py": "",
        "app/api/routes.py": "from app.services import billing\n\n" + body,
        "app/services/__init__.py": "",
        "app/services/billing.py": "from app.store import db\n\n" + body,
        "app/store/__init__.py": "",
        "app/store/db.py": body,
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / "README.md").write_text("# Flow\n", encoding="utf-8")
    return root


class FlowModel(MonorepoModel):
    """The honest scripted model, except that its main-flow diagram draws an import that is not."""

    def _on_prompt(self, text: str) -> AssistantMessage:
        reply = super()._on_prompt(text)
        if text.startswith("[design_guide S4 · section") and "### 0.2 Ana akış" in reply.text:
            start = reply.text.index("### 0.2 Ana akış tek resimde")
            end = reply.text.index("### 0.3")
            return say(reply.text[:start] + WRONG_FLOW + "\n" + reply.text[end:])
        return reply
