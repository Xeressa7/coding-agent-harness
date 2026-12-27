"""S2 durum dosyaları ve ajan bütünlüğü: yedekler, kilitli güncellemeler, iptal, eşzamanlı tur."""

import asyncio
import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from openhood.core.agent import Agent
from openhood.core.budget_store import BudgetStore
from openhood.core.checkpoints import Checkpoints
from openhood.core.config import SettingsWarning, load_settings
from openhood.core.events import TaskFinished
from openhood.core.permissions import PermissionManager
from openhood.core.provider_limits import LimitStore
from openhood.llm.base import LLMError, UsageLimitError
from openhood.llm.credentials import load_keys, save_key
from openhood.llm.retry import RetryingLLM, RetryPolicy
from openhood.llm.scripted import ScriptedLLM
from openhood.messages import AssistantMessage
from openhood.tools.base import ToolRegistry

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 16, 14, 0, tzinfo=UTC)


def test_two_corrupt_settings_files_keep_two_backups(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{bozuk birinci", encoding="utf-8")
    with pytest.warns(SettingsWarning, match=r"settings\.json\.corrupt"):
        load_settings(path)

    path.write_text("{bozuk ikinci", encoding="utf-8")
    with pytest.warns(SettingsWarning, match=r"settings\.json\.corrupt\.2"):
        load_settings(path)

    assert (tmp_path / "settings.json.corrupt").read_text(encoding="utf-8") == "{bozuk birinci"
    assert (tmp_path / "settings.json.corrupt.2").read_text(encoding="utf-8") == "{bozuk ikinci"


def test_two_budget_stores_keep_both_samples(tmp_path: Path) -> None:
    path = tmp_path / "learned.json"
    first, second = BudgetStore(path), BudgetStore(path)

    assert first.record("chatgpt", "5 saat", "p1", 10.0, NOW)
    assert second.record("go", "ay", "q1", 5.0, NOW)

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert set(raw["samples"]) == {"chatgpt", "go"}


def test_budget_store_forgets_samples_when_the_file_was_deleted(tmp_path: Path) -> None:
    path = tmp_path / "learned.json"
    store = BudgetStore(path)
    assert store.record("chatgpt", "5 saat", "p1", 10.0, NOW)
    path.unlink()

    assert store.record("chatgpt", "5 saat", "p2", 12.0, NOW)

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert [s["period"] for s in raw["samples"]["chatgpt"]["5 saat"]] == ["p2"]


def test_budget_store_does_not_overwrite_a_corrupt_file_with_stale_memory(tmp_path: Path) -> None:
    path = tmp_path / "learned.json"
    store = BudgetStore(path)
    assert store.record("chatgpt", "5 saat", "p1", 10.0, NOW)
    path.write_text("{bozuk", encoding="utf-8")

    assert store.record("go", "ay", "q1", 5.0, NOW) is False
    assert path.read_text(encoding="utf-8") == "{bozuk"


def test_concurrent_key_saves_keep_both_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.llm import credentials  # noqa: PLC0415

    path = tmp_path / "auth.json"
    real_write = credentials._write

    def slow_write(entries: dict[str, object], where: Path) -> None:
        time.sleep(0.05)
        real_write(entries, where)

    monkeypatch.setattr(credentials, "_write", slow_write)
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def save(name: str) -> None:
        barrier.wait()
        try:
            save_key(name, "secret", path)
        except BaseException as exc:  # pragma: no cover - yalnız hata görünür olsun diye
            errors.append(exc)

    threads = [threading.Thread(target=save, args=(name,)) for name in ("A_KEY", "B_KEY")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert not errors and not any(thread.is_alive() for thread in threads)
    assert load_keys(path) == {"A_KEY": "secret", "B_KEY": "secret"}


def test_budget_store_refuses_to_write_when_the_lock_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.core import budget_store  # noqa: PLC0415

    path = tmp_path / "learned.json"
    store = BudgetStore(path)
    assert store.record("chatgpt", "5 saat", "p1", 10.0, NOW)
    before = path.read_bytes()
    monkeypatch.setattr(budget_store, "_try_lock", lambda descriptor: None)

    assert store.record("go", "ay", "q1", 5.0, NOW) is False
    assert path.read_bytes() == before


def test_budget_store_refuses_to_write_when_the_lock_file_cannot_open(tmp_path: Path) -> None:
    path = tmp_path / "learned.json"
    (tmp_path / "learned.json.lock").mkdir()  # os.open of a directory fails
    store = BudgetStore(path)

    assert store.record("chatgpt", "5 saat", "p1", 10.0, NOW) is False
    assert not path.exists()


def test_limit_store_refuses_to_write_when_the_lock_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.core import provider_limits  # noqa: PLC0415

    path = tmp_path / "limits.json"
    store = LimitStore(path, clock=lambda: NOW)
    store.limit_hit("chatgpt", UsageLimitError("quota", "usage_limit_reached", "x"))
    before = path.read_bytes()
    monkeypatch.setattr(provider_limits, "_try_lock", lambda descriptor: None)

    store.limit_hit("opencode", UsageLimitError("quota", "usage_limit_reached", "x"))
    store.reply_ok("chatgpt")

    assert path.read_bytes() == before


def test_limit_store_refuses_to_write_when_the_lock_file_cannot_open(tmp_path: Path) -> None:
    path = tmp_path / "limits.json"
    (tmp_path / "limits.json.lock").mkdir()
    store = LimitStore(path, clock=lambda: NOW)

    store.limit_hit("chatgpt", UsageLimitError("quota", "usage_limit_reached", "x"))

    assert not path.exists()


def test_save_key_raises_when_the_lock_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.llm import credentials  # noqa: PLC0415

    path = tmp_path / "auth.json"
    save_key("A_KEY", "old", path)
    before = path.read_bytes()
    monkeypatch.setattr(credentials, "_try_lock", lambda descriptor: None)

    with pytest.raises(credentials.CredentialsError):
        save_key("B_KEY", "new", path)
    with pytest.raises(credentials.CredentialsError):
        credentials.remove_key("A_KEY", path)
    assert path.read_bytes() == before
    assert load_keys(path) == {"A_KEY": "old"}


def test_save_key_raises_when_the_lock_file_cannot_open(tmp_path: Path) -> None:
    from openhood.llm import credentials  # noqa: PLC0415

    path = tmp_path / "auth.json"
    save_key("A_KEY", "old", path)
    (tmp_path / "auth.json.lock").unlink(missing_ok=True)  # Windows cannot remove it while open
    (tmp_path / "auth.json.lock").mkdir()

    with pytest.raises(credentials.CredentialsError):
        save_key("B_KEY", "new", path)
    assert load_keys(path) == {"A_KEY": "old"}


def test_concurrent_limit_changes_keep_both_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "limits.json"
    first, second = LimitStore(path, clock=lambda: NOW), LimitStore(path, clock=lambda: NOW)
    real_write = LimitStore._write

    def slow_write(store: LimitStore) -> None:
        time.sleep(0.05)
        real_write(store)

    monkeypatch.setattr(LimitStore, "_write", slow_write)
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def hit(store: LimitStore, provider: str) -> None:
        barrier.wait()
        try:
            store.limit_hit(provider, UsageLimitError("quota", "usage_limit_reached", "x"))
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [
        threading.Thread(target=hit, args=(first, "chatgpt")),
        threading.Thread(target=hit, args=(second, "opencode")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert not errors and not any(thread.is_alive() for thread in threads)
    assert set(LimitStore(path, clock=lambda: NOW).active()) == {"chatgpt", "opencode"}


class BlockingCheckpoints:
    """`save` iş parçacığında bekler: iptal sırasında kaydın yarıda olduğu anı taklit eder."""

    broken: str | None = None

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.saved: list[str] = []

    def save(self, label: str, cancelled: threading.Event | None = None) -> str:
        self.started.set()
        self.release.wait(timeout=5)
        if cancelled is None or not cancelled.is_set():
            self.saved.append(label)
        return "a" * 40


async def test_cancelling_while_the_checkpoint_saves_leaves_no_late_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.core import agent as agent_module  # noqa: PLC0415

    monkeypatch.setattr(agent_module, "CHECKPOINT_CANCEL_WAIT_SECONDS", 0.05)
    checkpoints = BlockingCheckpoints()
    tools = ToolRegistry([])
    agent = Agent(
        ScriptedLLM([AssistantMessage(text="ok")]),
        tools,
        "talimat",
        permissions=PermissionManager(tmp_path, tools),
        root=tmp_path,
        checkpoints=checkpoints,  # type: ignore[arg-type]
    )
    seen: list[object] = []

    async def turn() -> None:
        async for event in agent.run("görev"):
            seen.append(event)

    task = asyncio.create_task(turn())
    try:
        while not checkpoints.started.is_set():
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1.0)
        assert checkpoints.saved == []  # still blocked: nothing saved yet
        finished = seen[-1]
        assert isinstance(finished, TaskFinished) and finished.reason == "cancelled"
        checkpoints.release.set()
        await asyncio.sleep(0.05)
        assert checkpoints.saved == []  # the late worker saw the cancel flag: no late point
    finally:
        checkpoints.release.set()
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task


async def test_a_real_blocked_checkpoint_save_returns_fast_and_adds_no_late_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.core import agent as agent_module  # noqa: PLC0415

    monkeypatch.setattr(agent_module, "CHECKPOINT_CANCEL_WAIT_SECONDS", 0.05)
    root = tmp_path / "proje"
    root.mkdir()
    (root / "a.txt").write_text("x", encoding="utf-8")
    points = Checkpoints(root, home=tmp_path / "shadow")
    started, release = threading.Event(), threading.Event()
    real_snapshot = points._snapshot  # pyright: ignore[reportPrivateUsage]

    def blocking_snapshot() -> str:
        started.set()
        release.wait(timeout=5)  # stands in for waiting on the process-global shadow lock
        return real_snapshot()

    monkeypatch.setattr(points, "_snapshot", blocking_snapshot)  # pyright: ignore[reportPrivateUsage]
    tools = ToolRegistry([])
    agent = Agent(
        ScriptedLLM([AssistantMessage(text="ok")]),
        tools,
        "talimat",
        permissions=PermissionManager(root, tools),
        root=root,
        checkpoints=points,
    )

    async def turn() -> None:
        async for _ in agent.run("görev"):
            pass

    task = asyncio.create_task(turn())
    try:
        while not started.is_set():
            await asyncio.sleep(0.005)
        began = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1.0)
        assert time.monotonic() - began < 0.5  # bounded wait: did not hang on the lock
        assert len(points) == 0
        release.set()
        await asyncio.sleep(0.1)
        assert len(points) == 0  # late worker checked the cancel flag before adding
    finally:
        release.set()
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    points.save("normal")
    assert len(points) == 1


class QuotaFailing:
    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.calls = 0

    async def complete(self, history: object, tools: object = ()) -> AssistantMessage:
        del history, tools
        self.calls += 1
        if self.error is not None:
            raise self.error
        return AssistantMessage(text="tamam")


class TimeoutObserver:
    def __init__(self) -> None:
        self.hits = 0
        self.oks = 0

    def limit_hit(self, provider: str, error: UsageLimitError) -> None:
        del provider, error
        self.hits += 1
        raise TimeoutError("lock timed out")

    def reply_ok(self, provider: str) -> None:
        del provider
        self.oks += 1
        raise TimeoutError("lock timed out")


async def test_an_observer_timeout_does_not_mask_a_quota_error() -> None:
    observer = TimeoutObserver()
    inner = QuotaFailing(LLMError("HTTP 429: usage_limit_reached", status=429))
    llm = RetryingLLM(
        inner,  # type: ignore[arg-type]
        RetryPolicy(jitter=0),
        provider="chatgpt",
        observer=observer,
    )

    with pytest.raises(UsageLimitError):
        await llm.complete([])
    assert observer.hits == 1 and inner.calls == 1


async def test_an_observer_timeout_does_not_mask_a_reply() -> None:
    observer = TimeoutObserver()
    llm = RetryingLLM(
        QuotaFailing(),  # type: ignore[arg-type]
        RetryPolicy(jitter=0),
        provider="chatgpt",
        observer=observer,
    )

    reply = await llm.complete([])

    assert reply.text == "tamam" and observer.oks == 1


async def test_a_slowly_locked_limit_store_does_not_block_the_event_loop_or_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openhood.core import provider_limits  # noqa: PLC0415

    monkeypatch.setattr(provider_limits, "_LOCK_WAIT_SECONDS", 1.0)
    path = tmp_path / "limits.json"
    holder, observer = LimitStore(path, clock=lambda: NOW), LimitStore(path, clock=lambda: NOW)
    holding, release = threading.Event(), threading.Event()
    real_write = LimitStore._write

    def slow_write(store: LimitStore) -> None:
        if store is holder:
            holding.set()
            release.wait(timeout=5)
        real_write(store)

    monkeypatch.setattr(LimitStore, "_write", slow_write)
    holder_thread = threading.Thread(
        target=lambda: holder.limit_hit(
            "chatgpt", UsageLimitError("quota", "usage_limit_reached", "x")
        )
    )
    holder_thread.start()
    try:
        while not holding.is_set():
            await asyncio.sleep(0.01)
        inner = QuotaFailing(LLMError("HTTP 429: usage_limit_reached", status=429))
        llm = RetryingLLM(
            inner,  # type: ignore[arg-type]
            RetryPolicy(jitter=0),
            provider="chatgpt",
            observer=observer,
        )
        began = time.monotonic()
        task = asyncio.create_task(llm.complete([]))
        await asyncio.sleep(0.05)
        assert time.monotonic() - began < 0.5  # the loop stayed responsive while the lock waited
        task.cancel()
        began = time.monotonic()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=0.5)
        assert time.monotonic() - began < 0.5  # cancel did not wait for the lock
    finally:
        release.set()
        holder_thread.join(timeout=5)
        await asyncio.sleep(0.1)


class FirstCallWaits:
    """İlk model çağrısı kapıda bekler; sonraki çağrılar hemen yanıtlar."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.gate = asyncio.Event()
        self.calls = 0

    async def complete(self, history: object, tools: object = ()) -> AssistantMessage:
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            await self.gate.wait()
        return AssistantMessage(text="ok")


async def test_a_second_run_is_rejected_while_a_turn_is_in_progress(tmp_path: Path) -> None:
    llm = FirstCallWaits()
    tools = ToolRegistry([])
    agent = Agent(
        llm,  # type: ignore[arg-type]
        tools,
        "talimat",
        permissions=PermissionManager(tmp_path, tools),
        root=tmp_path,
    )
    first_events: list[object] = []

    async def first_turn() -> None:
        async for event in agent.run("ilk"):
            first_events.append(event)

    task = asyncio.create_task(first_turn())
    try:
        await llm.started.wait()
        with pytest.raises(RuntimeError, match="in progress"):
            async for _ in agent.run("ikinci"):
                pass
        assert agent.running
        llm.gate.set()
        await task
        finished = first_events[-1]
        assert isinstance(finished, TaskFinished) and finished.reason == "done"
        assert llm.calls == 1
    finally:
        llm.gate.set()
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
