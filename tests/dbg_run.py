import asyncio, sys, tempfile
from pathlib import Path
sys.path.insert(0, "tests")
from design_support import *
from openhood.core.events import HarnessIntervened, ToolFinished, TaskFinished
async def main():
    root = Path(tempfile.mkdtemp()); make_project(root)
    llm = ReactiveLLM([use(call("bash","b0",command="ls")), READS, say(CARD), *interview_questions(),
        use(call("write_file","x",path="other.md",content="x")), fill_step(root), say("DOLDURMA BİTTİ"), say("tamam rapor")])
    agent = agent_for(root, llm)
    events = []
    try:
        await drive(agent, "Bu projenin mimari dokümanını hazırla.", events=events)
    except Exception as exc:
        print("EXC", exc)
    for e in events:
        if isinstance(e, HarnessIntervened): print("H", e.action, e.summary[:150])
        elif isinstance(e, ToolFinished): print("T", e.call.name, e.result.is_error, e.result.content[:100].replace("\n"," "))
        elif isinstance(e, TaskFinished): print("END", e.reason, e.error)
    print(len(llm.steps), "steps left")
    print((root/"docs/architecture/README.md").read_text(encoding="utf-8")[:6000]); print(list((root/"docs/architecture").iterdir()))
asyncio.run(main())
