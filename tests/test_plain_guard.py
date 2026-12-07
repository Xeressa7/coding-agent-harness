"""`--plain`: one failed task or one Ctrl+C ends the task, not the chat."""

import asyncio
from collections.abc import Sequence
from pathlib import Path

import pytest
from test_headless import install_model
from typer.testing import CliRunner

from openhood.cli import app as cli
from openhood.llm.responses import ResponsesError
from openhood.messages import AssistantMessage, Message, ToolSpec


class FirstFails:
    def __init__(self, exc: BaseException) -> None:
        self.exc = exc
        self.calls = 0

    async def complete(
        self, history: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AssistantMessage:
        self.calls += 1
        if self.calls == 1:
            raise self.exc
        return AssistantMessage(text="tamam cevap")


# asyncio.run turns the first Ctrl+C into a cancellation of the running work (a raw
# KeyboardInterrupt inside the model-call task would escape the loop, as a second Ctrl+C does).
@pytest.mark.parametrize(
    "exc",
    [ResponsesError("RATE_LIMIT 429"), asyncio.CancelledError()],
    ids=["model error", "ctrl-c"],
)
def test_the_chat_goes_on_after_a_failed_or_stopped_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: BaseException
) -> None:
    monkeypatch.chdir(tmp_path)
    model = FirstFails(exc)
    install_model(monkeypatch, model)

    result = CliRunner().invoke(cli.app, ["--plain"], input="selam\nikinci\n/exit\n")

    assert result.exit_code == 0, result.output
    assert model.calls == 2 and "tamam cevap" in result.stdout
    assert "Hata" in result.stderr or "Durduruldu" in result.stderr
