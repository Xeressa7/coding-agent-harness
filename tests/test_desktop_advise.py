"""The Kadro page's side of `/model advise`: the worded panel, the draft endpoints and what a
refusal says. Fake model lists, no network, no model call."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_advise_cli import make_session, snapshot_for

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop.api import create_desktop_app
from openhood.cli.desktop.service import DesktopService
from openhood.core import capability
from openhood.core.roles import parse_config

pytestmark = pytest.mark.anyio


@dataclass
class Page:
    session: ChatSession
    client: httpx.AsyncClient
    saved: list[Any]
    built: list[str]
    quota: dict[str, float] = field(default_factory=lambda: {"pct": 30.0})

    async def post(self, path: str, **body: Any) -> dict[str, Any]:
        reply = await self.client.post(f"/api/crew/{path}", params={"token": "tok"}, json=body)
        assert reply.status_code == 200, reply.text
        return reply.json()

    async def crew(self) -> dict[str, Any]:
        reply = await self.client.get("/api/crew", params={"token": "tok"})
        assert reply.status_code == 200, reply.text
        return reply.json()


@pytest.fixture
async def page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Page]:
    session, saved, built = make_session(tmp_path)
    service = DesktopService(session, lambda: session)
    transport = httpx.ASGITransport(app=create_desktop_app(service, "tok"))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        made = Page(session, client, saved, built)

        async def snapshot() -> Any:
            return snapshot_for(session, quota_pct=made.quota["pct"])

        monkeypatch.setattr(session, "_advise_snapshot", snapshot)
        yield made
    session.close(own_only=True)


def role_of(panel: dict[str, Any], role: str) -> dict[str, Any]:
    return next(r for r in panel["roles"] if r["role"] == role)


async def test_without_a_crew_the_page_says_who_works_and_what_is_known(page: Page) -> None:
    before = list(page.built)
    data = await page.crew()
    panel = data["panel"]
    assert data["status"] == "none" and panel["saved"] is False
    assert role_of(panel, "main")["now"]["value"] == "openai/lead"
    assert role_of(panel, "worker")["now"] is None
    assert panel["draft"]["changes"] == 0 and panel["draft"]["problems"] == []
    lead = next(a for a in role_of(panel, "worker")["alternatives"] if a["name"] == "lead")
    assert lead["cost"] == "$1,00" and lead["fit"] is not None
    # Nothing marks a row as the best one.
    assert not {"rank", "best", "recommended", "winner"} & set(lead)
    assert page.built == before and page.saved == []


async def test_what_is_not_known_is_said_and_never_shown_as_zero(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def lists(provider: Any) -> list[Any]:
        return []

    monkeypatch.undo()
    monkeypatch.setattr(page.session, "_load_models", lists)
    for row in (await page.crew())["panel"]["roles"]:
        for alt in row["alternatives"]:
            assert alt["fit"] is None or alt["fit"] > 0
            assert alt["quota"] in (copy.DESKTOP_ADVISE_UNKNOWN, copy.DESKTOP_ADVISE_UNREADABLE)
    unknown = {"status": "unknown", "reference_task_usd": None, "band": "unknown"}
    assert copy.desktop_advise_cost(unknown) == copy.DESKTOP_ADVISE_UNKNOWN
    assert copy.desktop_advise_context(None) == copy.DESKTOP_ADVISE_UNKNOWN
    quota: dict[str, Any] = {"status": "unreadable", "windows": [], "tasks_left": {},
                             "unlimited": None, "month_share_pct": None}  # fmt: skip
    assert copy.desktop_advise_quota(quota)[0] == copy.DESKTOP_ADVISE_UNREADABLE


async def test_a_draft_shows_its_changes_and_problems_and_can_be_dropped(page: Page) -> None:
    reply = await page.post("advise/draft", role="worker", value="openai/worker#low")
    assert reply["ok"] is True
    draft = reply["panel"]["draft"]
    assert draft["changes"] >= 1 and draft["can_apply"] is False
    assert {"role": "main", "slot": "model", "text": "Lider: model seçilmedi."} in draft["problems"]
    assert role_of(reply["panel"], "worker")["draft"]["effort"] == "low"
    spare = await page.post("advise/fallback", role="worker", value="anthropic/x")
    assert role_of(spare["panel"], "worker")["draft_spare"]["value"] == "anthropic/x"
    none = await page.post("advise/fallback", role="worker", value="")
    assert role_of(none["panel"], "worker")["draft_spare"] is None
    gone = await page.post("advise/clear", role="worker")
    assert role_of(gone["panel"], "worker")["draft"] is None
    await page.post("advise/draft", role="worker", value="openai/worker")
    reset = await page.post("advise/reset")
    assert reset["ok"] is True and reset["panel"]["draft"]["changes"] == 0
    assert (await page.post("advise/clear", role="nobody"))["ok"] is False
    assert (await page.post("advise/fallback", role="worker", value="bozuk"))["ok"] is False
    assert page.saved == []


async def test_the_leader_changes_only_when_asked(page: Page) -> None:
    for role, value in (("main", "openai/lead#high"), ("worker", "openai/worker"),
                        ("reviewer", "openai/lead")):  # fmt: skip
        reply = await page.post("advise/draft", role=role, value=value)
    draft = reply["panel"]["draft"]
    assert draft["can_apply"] is True and draft["main_changed"] is True
    assert draft["only_main"] is False
    assert (await page.post("advise/apply", include_main=False))["ok"] is True
    assert page.session.effort is None and page.saved[-1][1] is None
    after = await page.crew()
    assert after["status"] == "on" and after["panel"]["draft"]["changes"] == 0
    assert role_of(after["panel"], "worker")["working"] is True


async def test_a_stale_draft_is_refused_with_a_sentence_and_the_fresh_state(page: Page) -> None:
    for role, value in (("main", "openai/lead"), ("worker", "openai/worker"),
                        ("reviewer", "openai/lead")):  # fmt: skip
        await page.post("advise/draft", role=role, value=value)
    page.quota["pct"] = 55.0
    reply = await page.post("advise/apply", include_main=False)
    assert reply["ok"] is False and reply["text"] == copy.DESKTOP_ADVISE_STALE
    worker = role_of(reply["panel"], "worker")["alternatives"]
    assert any("%55 dolu" in alt["quota_detail"] for alt in worker)
    assert page.saved == []
    assert (await page.post("advise/apply", include_main=False))["ok"] is True


async def test_a_blocked_or_empty_draft_is_refused_without_terminal_words(page: Page) -> None:
    empty = await page.post("advise/apply", include_main=False)
    assert empty["ok"] is False and empty["text"] == copy.DESKTOP_ADVISE_EMPTY
    await page.post("advise/draft", role="worker", value="openai/worker")
    blocked = await page.post("advise/apply", include_main=False)
    assert blocked["ok"] is False and blocked["text"] == copy.DESKTOP_ADVISE_BLOCKED
    assert blocked["panel"]["draft"]["problems"]


async def test_a_reviewer_the_rules_doubt_is_applied_with_a_warning(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = snapshot_for(page.session)
    lead, worker = base.models
    models = (
        replace(lead, core_score=90.0),
        replace(worker, core_score=80.0),
        replace(lead, model="weak", name="weak", core_score=40.0),
    )

    async def snapshot() -> Any:
        return replace(base, models=models)

    monkeypatch.setattr(page.session, "_advise_snapshot", snapshot)
    for role, value in (("main", "openai/lead"), ("worker", "openai/worker"),
                        ("reviewer", "openai/weak")):  # fmt: skip
        reply = await page.post("advise/draft", role=role, value=value)
    draft = reply["panel"]["draft"]
    assert draft["can_apply"] is True and draft["problems"] == []
    weak = "Denetçi: bu model işçiden zayıf görünüyor. Yine de seçebilirsin."
    assert {"role": "reviewer", "slot": "model", "text": weak} in draft["warnings"]
    panel = (await page.session.run("/model advise")).text
    assert weak in panel and copy.ADVISE_ONLY_WARNINGS in panel and "much weaker" not in panel
    assert (await page.post("advise/apply", include_main=False))["ok"] is True
    assert page.saved[-1][0]["reviewer"] == "openai/weak"
    # What was picked by hand is what runs.
    assert page.session.roles.resolve("reviewer").model.model == "weak"


async def test_a_role_without_a_pick_runs_on_the_shared_side_job_model(page: Page) -> None:
    page.session.roles.config = parse_config({"subagent": "openai/worker"})
    panel = (await page.crew())["panel"]
    assert panel["saved"] is True
    assert role_of(panel, "worker")["shared"] is True and role_of(panel, "main")["shared"] is False
    await page.post("advise/clear", role="")
    fresh = await page.post("advise/draft", role="main", value="openai/lead")
    worker = role_of(fresh["panel"], "worker")
    assert worker["draft"] is None and worker["shared"] is True and worker["changed"] is False


async def test_opening_the_page_reads_lists_and_measures_but_asks_no_model(
    page: Page, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fetched: list[float] = []

    async def refresh(**options: Any) -> bool:
        fetched.append(options["timeout"])
        raise OSError("offline")

    monkeypatch.setattr(capability, "CACHE_FILE", tmp_path / "openrouter.json")
    monkeypatch.setattr(capability, "refresh_openrouter", refresh)
    before = list(page.built)
    assert (await page.post("advise/refresh"))["ok"] is True  # offline: shown as unknown
    assert page.session.served("openai") == ("lead", "worker")
    (tmp_path / "openrouter.json").write_text("{}", encoding="utf-8")
    await page.post("advise/refresh")
    assert len(fetched) == 1  # a fresh table is not read again
    assert page.built == before and page.saved == []


@pytest.mark.parametrize(
    ("problem", "role", "slot"),
    [
        ("worker: missing", "worker", "model"),
        ("worker: 'x/y' is not an id from the list", "worker", "model"),
        ("designer: x/y is not allowed (no image input)", "designer", "model"),
        ("worker: x/y is not allowed (under 5 tasks left before the quota resets)", "worker",
         "model"),
        ("main: effort of x/y must be one of: low, high or null", "main", "model"),
        ("main: a fallback from another provider is required", "main", "spare"),
        ("worker: a fallback is required, the quota of x cannot be read", "worker", "spare"),
        ("worker fallback: must be from another provider than x", "worker", "spare"),
        ("reviewer: must be another model family than the leader and worker's (gpt)", "reviewer",
         "model"),
        ("reviewer: must be another model family than the worker's (gpt)", "reviewer", "model"),
        ("main: leader is weaker than worker on shared coding/agentic evidence", "main", "model"),
        ("main: leader is too far below the best scored candidate on shared coding/agentic "
         "evidence", "main", "model"),
        ("main: leader has no verified benchmark score while scored candidates exist", "main",
         "model"),
        ("worker: a same-cost candidate has higher verified worker fit (x/y)", "worker", "model"),
        ("worker: takes half the work; a cheaper candidate with close verified worker fit is "
         "available (x/y)", "worker", "model"),
        ("reviewer: reviewer is much weaker than worker on shared coding/agentic evidence",
         "reviewer", "model"),
        ("reviewer: for your chosen leader and worker no candidate is both capable and "
         "independent; omit the reviewer role or change the leader/worker so a valid "
         "independent reviewer exists", "reviewer", "model"),
        ("main: x/y kullanılamıyor (not_listed)", "main", "model"),
        ("main yedeği: x/y kullanılabilirlik bilinmiyor, doğrulanamadı", "main", "spare"),
    ],
)  # fmt: skip
async def test_every_verifier_message_has_a_turkish_sentence(
    problem: str, role: str, slot: str
) -> None:
    found, where, text = copy.desktop_advise_problem(problem)
    assert (found, where) == (role, slot)
    assert text.startswith(copy.ROLE_CREW_LABELS[role]) and text.endswith(".")
    assert ";" not in text and problem.partition(": ")[2] not in text
    for word in (" is ", " the ", " must ", "missing", "not_listed"):
        assert word not in text
