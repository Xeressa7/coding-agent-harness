"""CLI contract for production advise: unified panel, explicit draft, safe apply."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop import crew as crew_data
from openhood.cli.desktop.api import create_desktop_app
from openhood.cli.desktop.service import DesktopService
from openhood.core import advise_draft, advise_evidence, crew_proposal
from openhood.core.anatomy import get_preset
from openhood.core.events import HarnessIntervened
from openhood.core.roles import Target, parse_config
from openhood.core.session_log import read_session
from openhood.llm.base import ModelInfo
from openhood.llm.providers import get_provider
from openhood.llm.scripted import ScriptedLLM

pytestmark = pytest.mark.anyio


def model(
    provider: str,
    name: str,
    *,
    worker: float = 80.0,
    family: str = "alpha",
) -> advise_evidence.ModelEvidence:
    return advise_evidence.ModelEvidence(
        provider=provider,
        model=name,
        name=name,
        family=family,
        efforts=("low", "high"),
        inputs=("text",),
        role_scores={
            "main": 80.0,
            "worker": worker,
            "reviewer": 80.0,
            "researcher": 80.0,
            "designer": 80.0,
        },
        core_score=80.0,
        role_coverage={r: 1.0 for r in advise_evidence.ROLE_ORDER},
        cost=advise_evidence.CostEvidence("known", 1.0, "mid", 1.0, "plan"),
        quota=advise_evidence.QuotaEvidence(
            "readable",
            (advise_evidence.LimitWindowEvidence("ay", 30.0),),
            {"ay": 20},
            None,
            1.0,
            "plan",
        ),
    )


def make_session(
    tmp_path: Path, *, model: str = "lead"
) -> tuple[ChatSession, list[Any], list[str]]:
    saved: list[Any] = []
    built: list[str] = []

    async def load_models(provider: Any) -> list[ModelInfo]:
        if provider.name == "openai":
            return [
                ModelInfo(slug="lead", display_name="lead", efforts=[]),
                ModelInfo(slug="worker", display_name="worker", efforts=[]),
            ]
        return []

    async def load_limits(provider: Any) -> list[Any]:
        return []

    def make_llm(provider: Any, model_name: str, effort: str | None) -> Any:
        built.append(f"{provider.name}/{model_name}")
        return ScriptedLLM([])

    def save_roles(*args: Any) -> None:
        saved.append(args)

    session = ChatSession(
        root=tmp_path,
        anatomy=get_preset("bash"),
        provider=get_provider("openai"),
        model=model,
        effort=None,
        make_llm=make_llm,
        load_models=load_models,
        load_prompt=lambda anatomy: "talimat",
        load_limits=load_limits,
        sessions_dir=tmp_path / "logs",
        role_ready=lambda name: (name == "openai", ""),
        save_roles=save_roles,
    )
    return session, saved, built


@pytest.fixture
async def session(tmp_path: Path) -> AsyncIterator[ChatSession]:
    made, _, _ = make_session(tmp_path)
    yield made
    made.close(own_only=True)


def snapshot_for(
    session: ChatSession, *, worker: float = 80.0, quota_pct: float = 30.0
) -> advise_evidence.AdviceSnapshot:
    lead = model("openai", "lead")
    worker_model = replace(
        model("openai", "worker", worker=worker),
        quota=advise_evidence.QuotaEvidence(
            "readable",
            (advise_evidence.LimitWindowEvidence("ay", quota_pct),),
            {"ay": 20},
            None,
            1.0,
            "plan",
        ),
        core_score=max(80.0, worker),
    )
    current = session._advise_current()  # pyright: ignore[reportPrivateUsage]
    return advise_evidence.AdviceSnapshot(
        models=(lead, worker_model),
        metadata=advise_evidence.SnapshotMetadata(
            capability_source="test", capability_version="1", capability_date="2026-12-30"
        ),
        current=current,
        web_tools=False,
        providers={"openai": "plan"},
    )


async def test_default_and_rules_are_identical_zero_llm_and_write_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, saved, built = make_session(tmp_path)
    state = {"worker": 80.0, "quota": 30.0}
    built_after_start = list(built)

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session, worker=state["worker"], quota_pct=state["quota"])

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    default = await session.run("/model advise")
    rules = await session.run("/model advise --rules")
    assert default.text == rules.text and default.data == rules.data
    assert "**Model kanıt paneli**" in default.text
    assert "Uygulama önizlemesi" in default.text
    assert copy.ADVISE_NO_DRAFT in (await session.run("/model advise apply")).text
    assert session.roles.config.roles == {}
    assert built == built_after_start
    assert saved == []
    session.close(own_only=True)


async def test_no_draft_panel_is_preview_only_and_apply_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, saved, _ = make_session(tmp_path)

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session)

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    session.roles.config = parse_config({"worker": "openai/worker", "reviewer": "openai/lead"})
    reply = await session.run("/model advise")
    assert not reply.failed and reply.data is not None
    assert reply.data["draft_selected"] is False
    assert reply.data["check"]["status"] == "check_passed"
    assert reply.data["apply_preview"]["can_apply"] is False
    assert "draft_not_selected" in reply.data["apply_preview"]["blockers"]
    assert "uygulanabilir" not in reply.text
    assert "seçilmiş taslak yok" in reply.text
    refused = await session.run("/model advise apply")
    assert refused.failed and refused.text == copy.ADVISE_NO_DRAFT
    assert saved == [] and session.roles.config.roles
    session.close(own_only=True)


async def test_apply_with_empty_selected_draft_refuses_clearly(
    session: ChatSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = {"worker": 80.0, "quota": 30.0}

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session, worker=state["worker"], quota_pct=state["quota"])

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    assert (await session.run("/model advise draft clear")).data is not None
    assert session._advise_draft is not None  # pyright: ignore[reportPrivateUsage]
    for args in ("apply", "apply main"):
        reply = await session.run(f"/model advise {args}")
        assert reply.failed and reply.text == copy.ADVISE_EMPTY_DRAFT


async def test_draft_selects_and_apply_writes_only_selected_complete_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, saved, _built = make_session(tmp_path)
    state = {"worker": 80.0, "quota": 30.0}

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session, worker=state["worker"], quota_pct=state["quota"])

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    reply = await session.run("/model advise draft main openai/lead#high")
    assert not reply.failed and saved == []
    await session.run("/model advise draft worker openai/worker#low")
    await session.run("/model advise draft reviewer openai/lead")
    reply = await session.run("/model advise compare")
    assert "Taslak değerlendirmesi" in reply.text
    assert reply.data is not None
    preview = reply.data["apply_preview"]
    assert preview["draft_main"] == "openai/lead#high"
    assert preview["main"] is None
    assert "main" not in preview["selected_roles"]
    assert preview["roles"]["worker"] == "openai/worker#low"
    assert preview["layers_to_open"] == ["model_roles", "subagents"]
    assert "düz `apply` ana modeli" in reply.text
    assert saved == []
    done = await session.run("/model advise apply main")
    assert not done.failed, done.text
    assert len(saved) == 1
    roles, main, layers, fallbacks = saved[0]
    assert roles == {"worker": "openai/worker#low", "reviewer": "openai/lead"}
    assert main == "openai/lead#high" and layers == ("model_roles", "subagents")
    assert fallbacks == {}
    assert session.roles.config.roles["worker"] == Target("openai", "worker", "low")
    events = [e for e in read_session(session.log.path) if getattr(e, "action", "") == "advise"]
    assert events and isinstance(events[-1], HarnessIntervened)
    assert events[-1].data and events[-1].data["main"] == "openai/lead#high"
    session.close(own_only=True)


async def test_plain_apply_never_switches_main_and_preview_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, saved, _ = make_session(tmp_path)
    state = {"worker": 80.0, "quota": 30.0}

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session, worker=state["worker"], quota_pct=state["quota"])

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    await session.run("/model advise draft main openai/lead#high")
    reply = await session.run("/model advise draft worker openai/worker#low")
    await session.run("/model advise draft reviewer openai/lead")
    compare = await session.run("/model advise compare")
    assert compare.data is not None
    preview = compare.data["apply_preview"]
    assert preview["main"] is None and preview["draft_main"] == "openai/lead#high"
    assert "main" not in preview["selected_roles"]
    assert "apply main" in reply.text
    done = await session.run("/model advise apply")
    assert not done.failed, done.text
    roles, main, _layers, _fallbacks = saved[0]
    assert main is None and set(roles) == {"worker", "reviewer"}
    assert session.roles.config.roles == {
        "worker": Target("openai", "worker", "low"),
        "reviewer": Target("openai", "lead"),
    }
    assert copy.ADVISE_MAIN_NOT_SWITCHED in done.text
    # A draft with only main is refused by plain apply.
    await session.run("/model advise draft clear")
    await session.run("/model advise draft main openai/lead#high")
    refused = await session.run("/model advise apply")
    assert refused.failed and refused.text == copy.ADVISE_ONLY_MAIN and len(saved) == 1
    await session.run("/model advise draft worker openai/worker#low")
    await session.run("/model advise draft reviewer openai/lead")
    ok = await session.run("/model advise apply main")
    assert not ok.failed, ok.text
    assert saved[-1][1] == "openai/lead#high"


async def test_apply_requires_selection_and_rules_apply_main_does_not_use_legacy(
    session: ChatSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = {"worker": 80.0, "quota": 30.0}

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session, worker=state["worker"], quota_pct=state["quota"])

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    assert (await session.run("/model advise --rules apply main")).text == copy.ADVISE_NO_DRAFT
    assert session.roles.config.roles == {}
    await session.run("/model advise --rules draft worker openai/worker#low")
    assert (
        await session.run("/model advise --rules apply main")
    ).text == copy.ADVISE_MAIN_NOT_SELECTED
    assert session.roles.config.roles == {}


async def test_stale_preview_requires_confirmation_and_config_change_is_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, saved, _ = make_session(tmp_path)
    state = {"worker": 80.0, "quota": 30.0}

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session, worker=state["worker"], quota_pct=state["quota"])

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    await session.run("/model advise draft main openai/lead")
    await session.run("/model advise draft worker openai/worker")
    await session.run("/model advise draft reviewer openai/lead")
    assert saved == []
    state["quota"] = 70.0
    stale = await session.run("/model advise apply")
    assert stale.failed and copy.ADVISE_STALE_PREVIEW in stale.text
    assert saved == []
    fresh = await session.run("/model advise apply")
    assert not fresh.failed, fresh.text
    assert len(saved) == 1
    # A config change between view and apply also fails closed.
    await session.run("/model advise draft main openai/lead")
    await session.run("/model advise draft worker openai/worker")
    await session.run("/model advise draft reviewer openai/lead")
    session.roles.config = parse_config({"worker": "openai/worker"})
    changed = await session.run("/model advise apply")
    assert changed.failed and len(saved) == 1
    session.close(own_only=True)


async def test_check_problem_blocks_apply_without_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, saved, _ = make_session(tmp_path)

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session, worker=95.0)

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    await session.run("/model advise draft main openai/lead")
    await session.run("/model advise draft worker openai/worker")
    await session.run("/model advise draft reviewer openai/lead")
    reply = await session.run("/model advise apply")
    assert reply.failed and "Yazılmadı" in reply.text
    assert saved == [] and session.roles.config.roles == {}
    assert reply.data is not None and reply.data["check"]["status"] == "policy_problems"
    session.close(own_only=True)


async def test_propose_failure_leaves_deterministic_panel_usable(
    session: ChatSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session)

    async def failing_propose() -> tuple[None, str]:
        return None, "model çağrısı başarısız"

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    monkeypatch.setattr(session, "_propose", failing_propose)
    reply = await session.run("/model advise --propose")
    assert reply.failed
    assert "**Model kanıt paneli**" in reply.text
    assert "model çağrısı başarısız" in reply.text
    assert copy.ADVISE_NO_LLM_RESULT in reply.text
    assert copy.ADVISE_NO_LLM not in reply.text
    assert reply.data is not None and reply.data["draft_selected"] is False
    assert session.roles.config.roles == {}


async def test_propose_exception_failure_panel_is_failed_and_usable(
    session: ChatSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session)

    async def broken_propose() -> tuple[None, str]:
        raise RuntimeError("boom")

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    monkeypatch.setattr(session, "_propose", broken_propose)
    reply = await session.run("/model advise --propose")
    assert reply.failed and reply.data is not None
    assert "**Model kanıt paneli**" in reply.text
    assert copy.crew_proposal_failed("model", "boom") in reply.text
    assert copy.ADVISE_NO_LLM_RESULT in reply.text
    assert session.crew_setup.thinking is False
    assert session.crew_setup.proposal is None
    panel = await session.run("/model advise")
    assert not panel.failed and "**Model kanıt paneli**" in panel.text


async def test_propose_cancellation_propagates_and_panel_stays_usable(
    session: ChatSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session)

    async def cancelled_propose() -> tuple[None, str]:
        raise asyncio.CancelledError

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    monkeypatch.setattr(session, "_propose", cancelled_propose)
    with pytest.raises(asyncio.CancelledError):
        await session.run("/model advise --propose")
    assert session.crew_setup.thinking is False
    assert session.crew_setup.proposal is None
    panel = await session.run("/model advise")
    assert not panel.failed and panel.data is not None
    assert "**Model kanıt paneli**" in panel.text


async def test_propose_cancellation_from_run_proposal_propagates(
    session: ChatSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session)

    async def cancelled(_ticket: int) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    monkeypatch.setattr(session, "run_proposal", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await session.run("/model advise --propose")


async def test_failed_reproposal_marks_older_llm_draft_stale_and_not_used(
    session: ChatSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session)

    async def failing_propose() -> tuple[None, str]:
        return None, "model çağrısı başarısız"

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    monkeypatch.setattr(session, "_propose", failing_propose)
    old = advise_draft.AdviceDraft(
        {"main": "openai/lead", "worker": "openai/worker", "reviewer": "openai/lead"}, {}, "llm"
    )
    session._advise_draft = old  # pyright: ignore[reportPrivateUsage]
    reply = await session.run("/model advise --propose")
    assert reply.failed and reply.data is not None
    assert "model çağrısı başarısız" in reply.text
    assert copy.ADVISE_STALE_LLM_DRAFT in reply.text
    assert copy.ADVISE_NO_LLM_RESULT in reply.text
    assert reply.data["draft"]["source"] == "llm"


async def test_advise_draft_clear_and_fallback_clear_validate_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, _saved, _ = make_session(tmp_path)

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session)

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    await session.run("/model advise draft main openai/lead")
    before = session._advise_draft  # pyright: ignore[reportPrivateUsage]
    for command in (
        "/model advise draft clear bogus",
        "/model advise draft fallback clear bogus",
    ):
        reply = await session.run(command)
        assert reply.failed and reply.text == copy.ADVISE_USAGE and reply.data is None
        assert session._advise_draft == before  # pyright: ignore[reportPrivateUsage]
    ok = await session.run("/model advise draft clear main")
    assert not ok.failed and ok.data is not None
    assert "main" not in ok.data["draft"]["roles"]
    session.close(own_only=True)


async def test_write_failure_keeps_roles_and_layers_as_they_were(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, saved, _ = make_session(tmp_path)
    before_anatomy = session.anatomy

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session)

    def broken(*args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    await session.run("/model advise draft main openai/lead")
    await session.run("/model advise draft worker openai/worker")
    await session.run("/model advise draft reviewer openai/lead")
    session._save_roles = broken  # pyright: ignore[reportPrivateUsage]
    reply = await session.run("/model advise apply")
    assert reply.failed and copy.ADVISE_SAVE_FAILED in reply.text
    assert saved == [] and session.roles.config.roles == {}
    assert session.anatomy == before_anatomy
    assert session._advise_draft is not None  # pyright: ignore[reportPrivateUsage]
    session.close(own_only=True)


async def test_desktop_bridge_uses_the_same_report_and_exact_apply_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, saved, _ = make_session(tmp_path)

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session)

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    bundle = await crew_data.advise(session)
    assert bundle == await session.advise_bundle()
    assert "report" in bundle and "roles" in bundle and "apply_preview" in bundle
    draft = await crew_data.advise_draft(session, "main", "openai/lead")
    assert draft["ok"] is True and draft["data"] is not None
    assert draft["data"]["draft"]["roles"]["main"] == "openai/lead"
    await crew_data.advise_draft(session, "worker", "openai/worker")
    await crew_data.advise_draft(session, "reviewer", "openai/lead")
    assert saved == []
    applied = await crew_data.advise_apply(session)
    assert applied["ok"] is True, applied
    assert len(saved) == 1 and saved[0][1] is None
    assert saved[0][0] == {"worker": "openai/worker", "reviewer": "openai/lead"}
    session.close(own_only=True)


async def test_default_rules_and_desktop_crew_do_zero_provider_calls_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, saved, built = make_session(tmp_path)
    calls: list[str] = []

    async def forbidden(provider: Any) -> list[Any]:
        calls.append(provider.name)
        raise AssertionError("provider network must not be called")

    monkeypatch.setattr(session, "_load_models", forbidden)
    monkeypatch.setattr(session, "_load_limits", forbidden)
    built_before = list(built)
    default = await session.run("/model advise")
    rules = await session.run("/model advise --rules")
    assert not default.failed and default.data is not None
    assert default.text == rules.text and default.data == rules.data
    assert calls == [] and built == built_before and saved == []
    # An unknown list is represented as unknown/unverified, never silently available.
    alternatives = [alt for role in default.data["roles"].values() for alt in role["alternatives"]]
    assert alternatives
    assert all(alt["availability"] == "unknown" for alt in alternatives)

    service = DesktopService(session, lambda: session)
    transport = httpx.ASGITransport(app=create_desktop_app(service, "tok"))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        crew_reply = await client.get("/api/crew", params={"token": "tok"})
        advise_reply = await client.get("/api/crew/advise", params={"token": "tok"})
        assert crew_reply.status_code == 200, crew_reply.text
        assert advise_reply.status_code == 200, advise_reply.text
        assert crew_reply.json()["advise"] == advise_reply.json()
    assert calls == [] and built == built_before and saved == []
    session.close(own_only=True)


@pytest.mark.parametrize(
    ("availability", "code", "word"),
    [
        ("unavailable", "balance", "kullanılamıyor"),
        ("unknown", "list_not_loaded", "kullanılabilirlik bilinmiyor"),
    ],
)
async def test_unavailable_or_unknown_model_cannot_apply(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    availability: str,
    code: str,
    word: str,
) -> None:
    session, saved, _ = make_session(tmp_path)
    base = snapshot_for(session)
    models = tuple(
        replace(m, availability=availability, availability_code=code) if m.model == "worker" else m
        for m in base.models
    )
    snap = replace(base, models=models)

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snap

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    await session.run("/model advise draft main openai/lead")
    await session.run("/model advise draft worker openai/worker")
    await session.run("/model advise draft reviewer openai/lead")
    reply = await session.run("/model advise apply")
    assert reply.failed and word in reply.text
    assert reply.data is not None
    assert reply.data["check"]["status"] != "check_passed"
    assert reply.data["apply_preview"]["can_apply"] is False
    assert saved == [] and session.roles.config.roles == {}
    # The alternative is shown as ineligible, not as a verified choice.
    expected_code = "unavailable" if availability == "unavailable" else "availability_unknown"
    alt = next(a for a in reply.data["roles"]["worker"]["alternatives"] if a["model"] == "worker")
    assert alt["availability"] == availability
    assert alt["refusal_code"] == expected_code and alt["role_facts"] == [expected_code]
    session.close(own_only=True)


async def _desktop_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[ChatSession, list[Any], httpx.AsyncClient]]:
    session, saved, _ = make_session(tmp_path)

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session)

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    service = DesktopService(session, lambda: session)
    transport = httpx.ASGITransport(app=create_desktop_app(service, "tok"))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        yield session, saved, client
    session.close(own_only=True)


async def test_desktop_advise_routes_require_token_and_apply_main_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async for session, saved, client in _desktop_client(tmp_path, monkeypatch):
        for method, url, body in (
            ("GET", "/api/crew/advise", None),
            ("POST", "/api/crew/advise/draft", {"role": "main", "value": "openai/lead"}),
            ("POST", "/api/crew/advise/apply", {"include_main": True}),
        ):
            for params in ({}, {"token": "wrong"}):
                reply = await client.request(
                    method, url, params=params, json=body if body else None
                )
                assert reply.status_code == 403, (method, url, params, reply.status_code)

        params = {"token": "tok"}
        advise = await client.get("/api/crew/advise", params=params)
        assert advise.status_code == 200 and advise.json() == await session.advise_bundle()
        bad_role = await client.post(
            "/api/crew/advise/draft",
            params=params,
            json={"role": "bogus", "value": "openai/lead"},
        )
        bad_value = await client.post(
            "/api/crew/advise/draft",
            params=params,
            json={"role": "worker", "value": "not-a-target"},
        )
        assert bad_role.status_code == 200 and bad_role.json()["ok"] is False
        assert bad_value.status_code == 200 and bad_value.json()["ok"] is False
        assert (await client.get("/api/crew/advise", params=params)).json()[
            "draft_selected"
        ] is False
        body = {"role": "main", "value": "openai/lead"}
        draft = await client.post("/api/crew/advise/draft", params=params, json=body)
        assert draft.status_code == 200 and draft.json()["ok"] is True
        for role, value in (("worker", "openai/worker"), ("reviewer", "openai/lead")):
            reply = await client.post(
                "/api/crew/advise/draft", params=params, json={"role": role, "value": value}
            )
            assert reply.json()["ok"] is True
        preview = await client.get("/api/crew/advise", params=params)
        assert preview.json()["apply_preview"]["main"] is None
        plain = await client.post("/api/crew/advise/apply", params=params, json={})
        assert plain.status_code == 200 and plain.json()["ok"] is True
        assert len(saved) == 1 and saved[0][1] is None
        # include_main=True is the only path that writes main.
        await client.post(
            "/api/crew/advise/draft",
            params=params,
            json={"role": "main", "value": "openai/lead#high"},
        )
        await client.post(
            "/api/crew/advise/draft",
            params=params,
            json={"role": "worker", "value": "openai/worker"},
        )
        await client.post(
            "/api/crew/advise/draft",
            params=params,
            json={"role": "reviewer", "value": "openai/lead"},
        )
        with_main = await client.post(
            "/api/crew/advise/apply", params=params, json={"include_main": True}
        )
        assert with_main.status_code == 200 and with_main.json()["ok"] is True
        assert len(saved) == 2 and saved[1][1] == "openai/lead#high"


async def test_desktop_advise_draft_rejects_clear_reset_empty_and_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async for session, saved, client in _desktop_client(tmp_path, monkeypatch):
        params = {"token": "tok"}
        good = await client.post(
            "/api/crew/advise/draft",
            params=params,
            json={"role": "main", "value": "openai/lead"},
        )
        assert good.status_code == 200 and good.json()["ok"] is True
        before = session._advise_draft  # pyright: ignore[reportPrivateUsage]
        assert before is not None and before.roles == {"main": "openai/lead"}
        cases = (
            ("reset", ""),
            ("clear", "worker"),
            ("", "worker opencode-go/hy4-flash"),
            ("worker", ""),
            ("worker", "not-a-target"),
            ("worker", "openai/lead opencode-go/hy4-flash"),
            ("fallback", "worker"),
        )
        for role, value in cases:
            reply = await client.post(
                "/api/crew/advise/draft",
                params=params,
                json={"role": role, "value": value},
            )
            assert reply.status_code == 200, (role, value, reply.text)
            assert reply.json()["ok"] is False, (role, value, reply.json())
            assert session._advise_draft == before  # pyright: ignore[reportPrivateUsage]
            assert session._advise_draft.roles == {"main": "openai/lead"}
        assert saved == []
        assert (await client.get("/api/crew/advise", params=params)).json()["draft"]["roles"] == {
            "main": "openai/lead"
        }


async def test_desktop_plain_advise_apply_does_not_share_source_main_to_blank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_root = tmp_path / "source"
    blank_root = tmp_path / "blank"
    source_root.mkdir()
    blank_root.mkdir()
    source, saved, _ = make_session(source_root)
    blank, _blank_saved, _ = make_session(blank_root, model="other")

    async def source_snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(source)

    async def blank_snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(blank)

    monkeypatch.setattr(source, "_advise_snapshot", source_snapshot)
    monkeypatch.setattr(blank, "_advise_snapshot", blank_snapshot)
    service = DesktopService(source, lambda: blank)
    first = service._new_tab()  # pyright: ignore[reportPrivateUsage]
    second = service._new_tab()  # pyright: ignore[reportPrivateUsage]
    assert first.tab.session is source and second.tab.session is blank
    transport = httpx.ASGITransport(app=create_desktop_app(service, "tok"))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        params = {"token": "tok", "session": first.id}
        for role, value in (
            ("main", "openai/lead"),
            ("worker", "openai/worker"),
            ("reviewer", "openai/lead"),
        ):
            reply = await client.post(
                "/api/crew/advise/draft", params=params, json={"role": role, "value": value}
            )
            assert reply.json()["ok"] is True, reply.text
        plain = await client.post("/api/crew/advise/apply", params=params, json={})
        assert plain.status_code == 200 and plain.json()["ok"] is True, plain.text
        assert saved and saved[0][1] is None and source.model == "lead"
        assert blank.model == "other"
        for role, value in (
            ("main", "openai/lead#low"),
            ("worker", "openai/worker"),
            ("reviewer", "openai/lead"),
        ):
            reply = await client.post(
                "/api/crew/advise/draft", params=params, json={"role": role, "value": value}
            )
            assert reply.json()["ok"] is True, reply.text
        with_main = await client.post(
            "/api/crew/advise/apply", params=params, json={"include_main": True}
        )
        assert with_main.status_code == 200 and with_main.json()["ok"] is True, with_main.text
        assert source.model == "lead" and source.effort == "low"
        assert blank.model == "lead" and blank.effort == "low"
    source.close(own_only=True)
    blank.close(own_only=True)


async def test_propose_draft_applies_through_same_check_and_rollback_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, saved, _ = make_session(tmp_path)

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snapshot_for(session)

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    proposal = crew_proposal.Proposal(
        picks={
            "main": crew_proposal.Pick(Target("openai", "lead", "high"), "llm"),
            "worker": crew_proposal.Pick(Target("openai", "worker", "low"), "llm"),
            "reviewer": crew_proposal.Pick(Target("openai", "lead"), "llm"),
        },
        by=Target("openai", "lead"),
    )

    async def fake_propose() -> tuple[crew_proposal.Proposal | None, str]:
        return proposal, ""

    monkeypatch.setattr(session, "_propose", fake_propose)
    reply = await session.run("/model advise --propose")
    assert not reply.failed and reply.data is not None
    assert reply.data["draft_selected"] is True and reply.data["draft"]["source"] == "llm"
    assert saved == []

    def broken(*args: Any) -> None:
        raise OSError("disk full")

    original = session._save_roles  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(session, "_save_roles", broken)
    failed = await session.run("/model advise apply main")
    assert failed.failed and copy.ADVISE_SAVE_FAILED in failed.text
    assert saved == [] and session.roles.config.roles == {}
    assert session._advise_draft is not None  # pyright: ignore[reportPrivateUsage]

    monkeypatch.setattr(session, "_save_roles", original)
    done = await session.run("/model advise apply main")
    assert not done.failed, done.text
    assert len(saved) == 1 and saved[0][1] == "openai/lead#high"
    assert saved[0][0] == {"worker": "openai/worker#low", "reviewer": "openai/lead"}


GOLDEN_FILE = Path(__file__).parent / "data" / "advise_golden.json"


def golden_snapshot_and_draft() -> tuple[advise_evidence.AdviceSnapshot, advise_draft.AdviceDraft]:
    def ev(
        provider: str,
        name: str,
        *,
        family: str,
        worker: float,
        main: float,
        reviewer: float,
        researcher: float,
        designer: float,
        core: float,
        cost: tuple[float, str],
        quota_pct: float,
        tasks: int,
        release: str,
    ) -> advise_evidence.ModelEvidence:
        scores = {
            "main": main,
            "worker": worker,
            "reviewer": reviewer,
            "researcher": researcher,
            "designer": designer,
        }
        return advise_evidence.ModelEvidence(
            provider=provider,
            model=name,
            name=name,
            family=family,
            efforts=("low", "high"),
            inputs=("text",),
            context=200000,
            training=False,
            limited_regions=False,
            release_date=release,
            availability="available",
            local=False,
            plan="plan",
            plan_included=None,
            role_scores=scores,
            core_score=core,
            role_coverage=dict.fromkeys(scores, 1.0),
            benchmarks={"aa_intelligence": 70.0},
            cost=advise_evidence.CostEvidence("known", cost[0], cost[1], cost[0], "plan"),
            quota=advise_evidence.QuotaEvidence(
                "readable",
                (advise_evidence.LimitWindowEvidence("ay", quota_pct),),
                {"ay": tasks},
                None,
                1.0,
                "plan",
            ),
        )

    models = (
        ev("p1", "lead", family="alpha", worker=90.0, main=92.0, reviewer=80.0,
           researcher=88.0, designer=70.0, core=91.0, cost=(2.0, "mid"), quota_pct=20.0,
           tasks=60, release="2026-01-02"),
        ev("p1", "worker", family="beta", worker=85.0, main=80.0, reviewer=82.0,
           researcher=84.0, designer=60.0, core=86.0, cost=(1.0, "cheap"), quota_pct=30.0,
           tasks=40, release="2026-01-03"),
        ev("p2", "reviewer", family="gamma", worker=78.0, main=82.0, reviewer=86.0,
           researcher=80.0, designer=75.0, core=85.0, cost=(3.0, "expensive"), quota_pct=50.0,
           tasks=20, release="2026-01-01"),
        ev("p2", "spare", family="delta", worker=70.0, main=70.0, reviewer=70.0,
           researcher=70.0, designer=60.0, core=72.0, cost=(0.5, "cheap"), quota_pct=10.0,
           tasks=80, release="2026-01-04"),
    )  # fmt: skip
    snapshot = advise_evidence.AdviceSnapshot(
        models=models,
        metadata=advise_evidence.SnapshotMetadata(
            capability_source="golden",
            capability_version="1",
            capability_date="2026-01-05",
            price_source="test",
            price_date="2026-01-04",
            plan_source="golden",
            notes=(),
        ),
        current=advise_evidence.CurrentCrew(
            {"main": "p1/lead", "worker": "p1/worker"},
            {},
            {"model_roles": False, "subagents": False, "memory": True},
            True,
        ),
        web_tools=False,
        providers={"p1": "plan", "p2": "plan"},
        served={"p1": ("lead", "worker"), "p2": ("reviewer", "spare")},
    )
    draft = advise_draft.AdviceDraft(
        {"main": "p1/lead#high", "worker": "p1/worker#low", "reviewer": "p2/reviewer"},
        {"main": "p2/spare"},
        "user",
    )
    return snapshot, draft


async def _golden_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ChatSession, list[Any], advise_evidence.AdviceSnapshot]:
    session, saved, _ = make_session(tmp_path)
    snap, draft = golden_snapshot_and_draft()

    async def snapshot() -> advise_evidence.AdviceSnapshot:
        return snap

    monkeypatch.setattr(session, "_advise_snapshot", snapshot)
    session._advise_draft = draft  # pyright: ignore[reportPrivateUsage]
    return session, saved, snap


async def test_shared_golden_fixture_cli_panel_bundle_equals_desktop_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    golden = json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))
    session, saved, snap = await _golden_session(tmp_path, monkeypatch)
    reply = await session.run("/model advise")
    assert not reply.failed and reply.data is not None
    assert reply.text == golden["panel"]
    canonical = json.dumps(reply.data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert hashlib.sha256(canonical.encode("utf-8")).hexdigest() == golden["bundle_sha256"]
    assert reply.data["check"]["status"] == golden["check_status"] == "check_passed"
    assert reply.data["apply_preview"]["can_apply"] is golden["can_apply"] is True
    assert reply.data["apply_preview"]["selected_roles"] == golden["selected_roles"]
    bundle = await crew_data.advise(session, include_main=True)
    assert bundle["apply_preview"]["main"] == "p1/lead#high"
    assert (await crew_data.advise(session)) == reply.data

    service = DesktopService(session, lambda: session)
    transport = httpx.ASGITransport(app=create_desktop_app(service, "tok"))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:35355") as client:
        params = {"token": "tok"}
        api = await client.get("/api/crew/advise", params=params)
        assert api.status_code == 200 and api.json() == reply.data
        crew = await client.get("/api/crew", params=params)
        assert crew.status_code == 200 and crew.json()["advise"] == reply.data
        with_main = await client.get("/api/crew/advise", params={**params, "include_main": "true"})
        assert with_main.json() == bundle
    # The structured report is the same object; snapshot metadata is the golden fixture's.
    assert reply.data["report"]["metadata"]["capability_source"] == "golden"
    assert snap.models[0].provider == "p1"
    assert saved == []
