"""The crew as the window shows it: a session's parts, the current role map, the candidates of
one role and the two ways to change it. Every number and reason comes from here."""

import math
from typing import Any

from openhood.cli import copy
from openhood.cli.commands import ChatSession
from openhood.cli.desktop.settings import plain
from openhood.core import capacity as gate
from openhood.core.advisor import Advice, Candidate, candidate_rows
from openhood.core.crew import CrewState
from openhood.core.roles import CREW_ROLES, Target, parse_target
from openhood.llm import plans, pricing
from openhood.llm.providers import PROVIDERS

JSON = dict[str, Any]
SHOWN_ROLES = ("main", *CREW_ROLES)
INPUT_KINDS = ("image", "video", "audio")


def view(state: CrewState) -> JSON:
    """One session's crew view with the words for it."""
    data = state.view()
    leader = data["leader"]
    leader["role_label"] = copy.ROLE_CREW_LABELS["main"]
    leader["state_label"] = copy.LEADER_STATE_LABELS[leader["state"]]
    totals = data["totals"]
    leader["headline"] = copy.crew_headline(
        leader["state"], totals["parts"], totals["running"], totals["failed"]
    )
    totals["tally"] = copy.crew_tally(totals)
    for part in data["parts"]:
        part["role_label"] = copy.role_name(part["role"])
        part["state_label"] = copy.PART_STATE_LABELS[part["state"]]
    data["notes"] = [
        {
            "code": note["code"],
            "role": note["role"],
            "text": copy.crew_note(note["code"], note["role"], note["summary"]),
        }
        for note in data["notes"]
    ]
    return data


def inputs_of(provider: str, model: str) -> JSON:
    """Image, video and audio input: true, false, or null when unknown."""
    found = pricing.input_types(provider, model)
    return {kind: None if found is None else kind in found for kind in INPUT_KINDS}


def _per_month(share: float | None) -> int | None:
    """About how many tasks a month holds, from one task's share of it."""
    return math.floor(100 / share) if share else None


def _main_target(session: ChatSession) -> Target:
    return Target(session.provider.name, session.model, session.effort)


def _pinned(session: ChatSession, value: str) -> Target:
    """The model the user's `subagent_args` force on every part."""
    try:
        return parse_target(value)
    except ValueError:  # a bare model name of the main provider
        return Target(session.provider.name, value)


def _training(target: Target) -> bool:
    """Whether what is written to this model is used to train it."""
    facts = pricing.live_facts(target.provider, target.model)
    return facts is not None and facts.training


def _why(role: str, target: Target, worker: Target, picked: bool) -> str:
    """The one sentence on a role card; it never carries a number."""
    if picked:
        return copy.DESKTOP_CREW_WHY_PICKED
    if role == "designer" and inputs_of(target.provider, target.model)["image"] is not True:
        return copy.CREW_IMAGE_UNKNOWN
    if role == "reviewer" and pricing.base_id(target.model) == pricing.base_id(worker.model):
        return copy.DESKTOP_CREW_WHY_SHARED
    return copy.DESKTOP_CREW_NEEDS[role]


def _role_row(session: ChatSession, role: str, target: Target, reason: str, why: str) -> JSON:
    verdict = session.roles.verdict(target, leader=role == "main")
    capacity = verdict.capacity
    return {
        "role": role,
        "label": copy.ROLE_CREW_LABELS[role],
        "provider": target.provider,
        "provider_label": copy.provider_label(target.provider),
        "model": target.model,
        "effort": target.effort,
        "reason": reason,
        "why": why,
        "training": _training(target),
        "tasks_per_month": _per_month(capacity.month_pct if capacity else None),
        "unlimited": plans.unlimited(target.provider, target.model),
        "inputs": inputs_of(target.provider, target.model),
    }


def _proposal(advice: Advice) -> JSON:
    items = dict(advice.roles)
    if advice.leader is not None:
        items["main"] = advice.leader
    out: JSON = {}
    for role in SHOWN_ROLES:
        item = items.get(role)
        if item is not None:
            worker = items.get("worker", item)
            out[role] = {
                "provider": item.target.provider,
                "provider_label": copy.provider_label(item.target.provider),
                "model": item.target.model,
                "effort": item.target.effort,
                "why": _why(role, item.target, worker.target, False),
                "unlimited": item.unlimited,
                "training": _training(item.target),
                "reason": copy.advise_why(item, advice.chatgpt_plan),
                "inputs": inputs_of(item.target.provider, item.target.model),
                "tasks_per_month": _per_month(
                    item.verdict.capacity.month_pct if item.verdict.capacity else None
                ),
            }
    return out


def is_on(session: ChatSession) -> bool:
    """Whether a task of this session has the crew: both layers are open."""
    return session.anatomy.model_roles and session.anatomy.subagents


async def current(session: ChatSession) -> JSON:
    """Who would take each role now, and what accepting the proposal would write."""
    advice = await session.advice()
    await session.roles.refresh_quota()
    layers_on = session.anatomy.model_roles
    rows: list[JSON] = []
    worker = session.roles.resolve("worker").model if layers_on else _main_target(session)
    for role in SHOWN_ROLES:
        if role == "main":
            target, reason = _main_target(session), copy.CREW_MAIN_REASON
            why = copy.DESKTOP_CREW_NEEDS[role]
        elif not layers_on:
            target, reason = _main_target(session), copy.CREW_LAYER_OFF
            why = copy.DESKTOP_CREW_WHY_OFF
        else:
            route = session.roles.resolve(role)
            target, reason = route.model, route.reason
            if route.target is None:
                why = copy.DESKTOP_CREW_WHY_STAYS
            else:
                why = _why(role, target, worker, route.rule == "override")
            if pinned := session.pinned_model():
                target, reason = _pinned(session, pinned), copy.CREW_PINNED
                why = copy.DESKTOP_CREW_WHY_PINNED
        rows.append(_role_row(session, role, target, reason, why))
    return {
        "roles": rows,
        "proposal": _proposal(advice),
        "layers_on": is_on(session),
    }


def _why_not(session: ChatSession, role: str, row: Candidate, worker: str) -> str:
    """The one sentence against a candidate; empty when it fits."""
    provider, model = row.provider, row.model
    if row.training:
        return copy.CREW_TRAINING
    held = session.limited_providers().get(provider)
    if held is not None:
        return copy.limit_held_line(held)
    if (
        plans.has_allowances(provider)
        and plans.allowance(provider, model) is None
        and not row.unlimited
    ):
        return copy.CREW_QUOTA_UNKNOWN
    verdict: gate.Verdict = session.roles.verdict(Target(provider, model), leader=role == "main")
    if not verdict.ok:
        return copy.crew_over_plan(_per_month(row.month_pct))
    if role == "designer":
        if row.inputs is None:
            return copy.CREW_IMAGE_UNKNOWN
        if "image" not in row.inputs:
            return copy.CREW_NEEDS_IMAGE
    if role == "reviewer" and pricing.base_id(model) == worker:
        return copy.CREW_SAME_AS_WORKER
    return ""


async def candidates(session: ChatSession, role: str) -> JSON | None:
    """Every model of the connected providers for one role; None for an unknown role."""
    if role not in SHOWN_ROLES:
        return None
    advice = await session.advice()
    await session.roles.refresh_quota()
    main = _main_target(session)
    if role == "main":
        now = main
    else:
        now = session.roles.resolve(role).model if session.anatomy.model_roles else main
    worker = session.roles.resolve("worker").model if session.anatomy.model_roles else main
    # A provider with no fixed levels (ChatGPT) names them per model: known for the leader's.
    levels = await _main_levels(session) if role == "main" else []
    out: list[JSON] = []
    for provider in advice.inputs["connected"]:
        for row in candidate_rows(provider, session.served(provider)):
            reason = _why_not(session, role, row, pricing.base_id(worker.model))
            out.append(
                {
                    "value": f"{row.provider}/{row.model}",
                    "provider": row.provider,
                    "provider_label": copy.provider_label(row.provider),
                    "model": row.model,
                    "name": row.name,
                    "description": row.description,
                    "efforts": _efforts(row)
                    or (levels if (row.provider, row.model) == (main.provider, main.model) else []),
                    "context": row.context,
                    "inputs": inputs_of(row.provider, row.model),
                    "tasks_per_month": _per_month(row.month_pct),
                    "unlimited": row.unlimited,
                    "training": row.training,
                    "current": (row.provider, row.model) == (now.provider, now.model),
                    "suitable": not reason,
                    "reason": reason,
                }
            )
    out.sort(key=lambda r: not r["suitable"])  # stable: smallest quota share stays first
    return {"role": role, "label": copy.ROLE_CREW_LABELS[role], "candidates": out}


def _efforts(row: Candidate) -> list[str]:
    """Levels `set_role` accepts for this model; the provider's when the model names none."""
    offered = PROVIDERS[row.provider].efforts
    return [e for e in row.efforts if e in offered] or list(offered)


async def _main_levels(session: ChatSession) -> list[str]:
    picker = (await session.run("/effort")).picker
    known = copy.DESKTOP_CREW_EFFORTS
    return [c.value for c in picker.choices if c.value in known] if picker else []


def _refused(text: str) -> JSON:
    return {"ok": False, "text": text}


async def set_role(session: ChatSession, role: str, value: str) -> JSON:
    """One role's model, as the person picked it (`provider/model` or with `#effort`)."""
    if role not in SHOWN_ROLES:
        return _refused(copy.CREW_UNKNOWN_ROLE)
    try:
        target = parse_target(value)
    except ValueError:
        return _refused(copy.crew_bad_model(value))
    offered = PROVIDERS[target.provider].efforts
    # For the leader of a provider with no fixed levels, `/effort` checks the level itself.
    if target.effort and target.effort not in offered and (offered or role != "main"):
        return _refused(copy.crew_bad_model(value))
    ready, how = session.roles.ready(target.provider)
    if not ready:
        return _refused(copy.crew_not_ready(target.provider, how))
    if role == "main":
        reply = await session.run(f"/model {target.label}")
        ok = (session.provider.name, session.model) == (target.provider, target.model)
        if ok and (target.effort or session.effort):  # no level in the value: the default
            await session.run(f"/effort {target.effort or copy.EFFORT_DEFAULT}")
        return {"ok": ok, "text": plain(reply.text)}
    kinds = pricing.input_types(target.provider, target.model)
    if role == "designer" and kinds is not None and "image" not in kinds:
        return _refused(copy.CREW_NEEDS_IMAGE)
    reply = session.assign_role(role, value.strip())
    return {"ok": not reply.failed, "text": plain(reply.text)}


async def apply(session: ChatSession, main: bool) -> JSON:
    """Accept the whole proposal."""
    reply = await session.apply_advice(main)
    return {"ok": not reply.failed, "text": plain(reply.text)}
