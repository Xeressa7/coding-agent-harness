"""The crew as the window shows it: a session's parts, the crew or its proposal, the candidates
of one role and the ways to change it. Every number and reason comes from here."""

import asyncio
import functools
import json
import math
import time
from collections.abc import Awaitable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

from openhood.cli import copy
from openhood.cli.commands import ChatSession, CommandReply
from openhood.cli.desktop.settings import plain
from openhood.cli.desktop.viewmodel import verb_of
from openhood.core import capability, effort_policy
from openhood.core.advise_draft import parse_target_label
from openhood.core.advise_evidence import ROLE_ORDER
from openhood.core.advisor import Candidate, candidate_rows
from openhood.core.anatomy import researcher_has_web
from openhood.core.crew import MAX_ACTIONS, CrewState
from openhood.core.crew_proposal import Proposal, fact_against, family, tasks_left
from openhood.core.roles import CREW_ROLES, SHARED_ROLE, Target, parse_target
from openhood.llm import plans, pricing
from openhood.llm.base import ModelInfo
from openhood.tools.base import short
from openhood.tools.subagent_progress import ACTION_WIDTH, one_line

JSON = dict[str, Any]
SHOWN_ROLES = ("main", *CREW_ROLES)
INPUT_KINDS = ("image", "video", "audio")
MEASURES_MAX_AGE = 24 * 3600  # seconds; the benchmark table changes slowly
MEASURES_TIMEOUT = 8.0  # the page waits for it


# A live report names the tool but not its category, which picks the icon.
_CATEGORY = {
    "read_file": "read",
    "list_dir": "read",
    "skill": "read",
    "search": "search",
    "glob": "search",
    "edit_file": "write",
    "write_file": "write",
    "delete_file": "write",
    "bash": "exec",
    "fetch_url": "network",
}


class _Call(NamedTuple):
    tool: str
    target: str
    category: str | None = None
    failed: bool = False


@functools.lru_cache(maxsize=32)
def _logged(path: str, size: int) -> tuple[tuple[datetime, _Call], ...]:
    """Every tool call in a child's own log. `size` only keys the cache. The lines are filtered
    as text first: most of a log is streamed text."""
    calls: dict[str, tuple[datetime, _Call]] = {}
    with Path(path).open(encoding="utf-8") as lines:
        for line in lines:
            if '"kind":"tool_' not in line[:120]:
                continue
            try:
                event = json.loads(line)
                name, key = event["call"]["name"], event["call"]["id"]
                if event["kind"] == "tool_started":
                    target = short(event.get("summary") or "", ACTION_WIDTH)
                    call = _Call(name, target, event.get("category"))
                    calls[key] = (datetime.fromisoformat(event["timestamp"]), call)
                elif event["kind"] == "tool_finished" and event["result"]["is_error"]:
                    if key in calls:
                        at, call = calls[key]
                        calls[key] = (at, call._replace(failed=True))
            except (ValueError, KeyError, TypeError):
                continue  # a line cut short by a crash
    return tuple(calls.values())


def _own_calls(part: JSON) -> list[_Call]:
    """An ended part's calls from its own log; empty when the log is not known or gone. A
    follow-up writes on in the same log, so only the part's own time counts."""
    path = Path(part["log_path"])
    if path.suffix != ".jsonl" or not part["started_at"] or not part["ended_at"]:
        return []
    try:
        logged = _logged(str(path), path.stat().st_size)
    except (OSError, UnicodeDecodeError):
        return []
    start, end = (datetime.fromisoformat(part[key]) for key in ("started_at", "ended_at"))
    return [call for at, call in logged if start <= at <= end]


def _trail(part: JSON) -> JSON:
    """What the part did, in order: from its own log once it ended, from its live reports until
    then. Reads in a row share a line."""
    calls = _own_calls(part)
    cut = part["actions_cut"]
    running = part["state"] == "running"
    partial = not calls and bool(part["actions"]) and not running
    if calls:
        calls = [c for i, c in enumerate(calls) if i == 0 or c != calls[i - 1]]
        cut = max(0, len(calls) - MAX_ACTIONS)
        calls = calls[cut:]
    else:
        calls = [_Call(tool, target) for tool, target in part["actions"]]
    rows: list[JSON] = []
    reads: list[str] = []
    for index, call in enumerate(calls):
        form = "failed" if call.failed else "done"
        if running and index == len(calls) - 1:
            form = "running"
        if call.tool == "read_file" and form == "done":
            if call.target in reads:
                continue
            reads.append(call.target)
            if len(reads) > 1:
                rows[-1]["label"] = copy.crew_files_read(len(reads))
                rows[-1]["target"] = ", ".join(reads)
                continue
        else:
            reads = []
        rows.append(
            {
                "verb": verb_of(call.tool, call.category or _CATEGORY.get(call.tool)),
                "label": copy.tool_verb(call.tool, form),
                "target": "" if call.target == call.tool else call.target,
                "bad": call.failed,
            }
        )
    return {
        "rows": rows,
        "cut": copy.crew_steps_cut(cut) if cut else "",
        "note": copy.DESKTOP_CREW_STEPS_PARTIAL if partial else "",
    }


def view(state: CrewState, task: int | None = None) -> JSON:
    """One session's crew view of a task (None: the latest) with the words for it."""
    data = state.view(task=task)
    leader = data["leader"]
    leader["role_label"] = copy.ROLE_CREW_LABELS["main"]
    leader["state_label"] = copy.LEADER_STATE_LABELS[leader["state"]]
    totals = data["totals"]
    leader["headline"] = copy.crew_headline(
        leader["state"], totals["parts"], totals["running"], totals["failed"]
    )
    totals["tally"] = copy.crew_tally(totals)
    leader["provider_label"] = copy.provider_label(leader["provider"] or "")
    for entry in data["flow"]:
        if entry["kind"] == "leader":
            entry["line"] = one_line(entry["text"]) or (
                "" if entry["final"] else copy.crew_looked(entry["steps"], entry["acted"])
            )
    for item in data["tasks"]:
        item["label"] = f"{item['index'] + 1}. {item['title']}"
    for part in data["parts"]:
        part["role_label"] = copy.role_name(part["role"])
        part["state_label"] = copy.PART_STATE_LABELS[part["state"]]
        part["provider_label"] = copy.provider_label(part["provider"] or "")
        part["trail"] = _trail(part)
        for key in ("actions", "actions_cut", "log_path", "ended_at"):  # only the trail needs them
            del part[key]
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


def _fallback(target: Target, spare: Target | None, reason: str) -> JSON | None:
    if spare is None or spare.provider == target.provider:
        return None
    return {"provider": spare.provider, "model": spare.model, "effort": spare.effort,
            "reason": reason}  # fmt: skip


def _role_row(
    session: ChatSession, role: str, target: Target, reason: str, fallback: JSON | None
) -> JSON:
    verdict = session.roles.verdict(target, leader=role == "main")
    capacity = verdict.capacity
    return {
        "role": role,
        "label": copy.ROLE_CREW_LABELS[role],
        "provider": target.provider,
        "provider_label": copy.provider_label(target.provider),
        "model": target.model,
        "effort": target.effort,
        "training": _training(target),
        "reason": reason,
        "fallback": fallback,
        "tasks_per_month": _per_month(capacity.month_pct if capacity else None),
        "unlimited": plans.unlimited(target.provider, target.model),
        "inputs": inputs_of(target.provider, target.model),
    }


def is_on(session: ChatSession) -> bool:
    """Whether a task of this session has the crew: both layers are open."""
    return session.anatomy.model_roles and session.anatomy.subagents


def _proposed_rows(session: ChatSession, proposal: Proposal) -> list[JSON]:
    return [
        _role_row(
            session,
            role,
            pick.target,
            pick.reason or copy.CREW_PICKED,
            _fallback(pick.target, pick.fallback, pick.fallback_reason),
        )
        for role in SHOWN_ROLES
        if (pick := proposal.picks.get(role)) is not None
    ]


def _crew_rows(session: ChatSession) -> list[JSON]:
    """The crew at work: each with the sentence of the accepted proposal, or that the user
    picked it."""
    accepted = session.crew_setup.accepted
    chosen = session.roles.config.roles
    rows: list[JSON] = []
    for role in SHOWN_ROLES:
        if role == "main":
            target, reason = _main_target(session), copy.CREW_MAIN_REASON
        else:
            route = session.roles.resolve(role)
            target, reason = route.model, route.reason
            if role in chosen or SHARED_ROLE in chosen:
                reason = copy.CREW_PICKED
        pick = accepted.picks.get(role) if accepted is not None else None
        if pick is not None and pick.reason and pick.target[:2] == target[:2]:
            reason = pick.reason
        if role != "main" and (pinned := session.pinned_model()):
            target, reason = _pinned(session, pinned), copy.CREW_PINNED
        spare = session.roles.config.fallbacks.get(role)
        why = pick.fallback_reason if pick is not None and pick.fallback == spare else ""
        rows.append(_role_row(session, role, target, reason, _fallback(target, spare, why)))
    return rows


async def current(session: ChatSession) -> JSON:
    """The crew as it stands: nothing until asked, then the proposal, then the crew at work.
    No model is chosen or asked here. `advise` is the shared deterministic report."""
    setup, status = session.crew_setup, session.crew_status()
    rows: list[JSON] = []
    by: Target | None = None
    proposal: Proposal | None = None
    if status == "proposed" and setup.proposal is not None:
        proposal, by = setup.proposal, setup.proposal.by
        await session.roles.refresh_quota()
        rows = _proposed_rows(session, proposal)
    elif status == "on":
        await session.roles.refresh_quota()
        rows = _crew_rows(session)
        by = setup.accepted.by if setup.accepted is not None else None
    data: JSON = {
        "status": status,
        "proposed_by": None if by is None else {"provider": by.provider, "model": by.model},
        "roles": rows,
        "proposal": {row["role"]: row for row in rows} if proposal is not None else {},
        "layers_on": is_on(session),
        "plans": session.plans(),
    }
    if proposal is not None:
        data["cost_text"] = copy.crew_proposal_cost(proposal)
    if setup.error:
        data["error"] = setup.error
    data["advise"] = await session.advise_bundle()
    data["panel"] = panel(session, data["advise"])
    return data


def _why_not(
    session: ChatSession,
    role: str,
    row: Candidate,
    worker_family: str,
    leader_family: str = "",
) -> str:
    """The one sentence against a candidate; empty when it can take the role. The same facts
    the proposal is checked against; empty families mean that constraint does not apply."""
    held = session.limited_providers().get(row.provider)
    if held is not None and not row.training:
        return copy.limit_held_line(held)
    capacity = session.roles.verdict(Target(row.provider, row.model)).capacity
    match fact_against(role, row, tasks_left(capacity, session.roles.windows(row.provider))):
        case "training":
            return copy.CREW_TRAINING
        case "not_included":
            return copy.CREW_NOT_IN_PLAN
        case "exhausted":
            return copy.CREW_EXHAUSTED
        case "image_unknown":
            return copy.CREW_IMAGE_UNKNOWN
        case "needs_image":
            return copy.CREW_NEEDS_IMAGE
        case _:
            if role == "researcher":
                anatomy = getattr(session, "anatomy", None)
                allowed = anatomy is not None and researcher_has_web(anatomy)
                return "" if allowed else copy.CREW_NO_WEB
            if role != "reviewer":
                return ""
            kind = family(row.model)
            if worker_family and leader_family and kind == worker_family == leader_family:
                return copy.CREW_SAME_AS_BOTH
            if leader_family and kind == leader_family:
                return copy.CREW_SAME_AS_LEADER
            if worker_family and kind == worker_family:
                return copy.CREW_SAME_AS_WORKER
            return ""


def _target_of(session: ChatSession, role: str) -> Target:
    """Who has the role: in the pending proposal, else at work."""
    proposal = session.crew_setup.proposal
    if proposal is not None and (pick := proposal.picks.get(role)) is not None:
        return pick.target
    if role == "main" or not session.anatomy.model_roles:
        return _main_target(session)
    return session.roles.resolve(role).model


async def candidates(session: ChatSession, role: str) -> JSON | None:
    """Every model of the connected providers for one role; None for an unknown role."""
    if role not in SHOWN_ROLES:
        return None
    advice = await session.advice()
    await session.roles.refresh_quota()
    now = _target_of(session, role)
    worker = _target_of(session, "worker")
    out: list[JSON] = []
    rows = [
        row
        for provider in advice.inputs["connected"]
        for row in candidate_rows(provider, session.served(provider))
    ]
    main = _main_target(session)
    worker_family = leader_family = ""
    if role == "reviewer":
        worker_family, leader_family = family(worker.model), family(main.model)
        fit = [r for r in rows if not _why_not(session, role, r, "")]
        avoid = {worker_family, leader_family}
        if not any(family(r.model) not in avoid for r in fit):
            leader_family = ""
            if not any(family(r.model) != worker_family for r in fit):
                worker_family = ""  # one family only: the reviewer shares it
    # A provider with no fixed levels (ChatGPT) names them per model: known for the leader's.
    levels = await _main_levels(session) if role == "main" else []
    known = getattr(session, "_models", {})
    served = {
        provider: {m.slug: m for m in known.get(provider, ())}
        for provider in advice.inputs["connected"]
    }
    for row in rows:
        reason = _why_not(session, role, row, worker_family, leader_family)
        info = served.get(row.provider, {}).get(row.model)
        out.append(
            {
                "value": f"{row.provider}/{row.model}",
                "provider": row.provider,
                "provider_label": copy.provider_label(row.provider),
                "model": row.model,
                "name": row.name,
                "description": row.description,
                "efforts": _row_efforts(row, info)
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


def _row_efforts(row: Candidate, info: ModelInfo | None = None) -> list[str]:
    """Levels `set_role` accepts for this model, from the shared effort policy."""
    info_efforts = [e.name for e in info.efforts] if info is not None else None
    return list(effort_policy.supported_efforts(row.provider, row.efforts, info_efforts))


async def _main_levels(session: ChatSession) -> list[str]:
    picker = (await session.run("/effort")).picker
    known = copy.DESKTOP_CREW_EFFORTS
    return [c.value for c in picker.choices if c.value in known] if picker else []


def _refused(text: str) -> JSON:
    return {"ok": False, "text": text}


def _efforts(session: ChatSession, target: Target) -> list[str]:
    """The levels the drawer offers for this model: what is offered must also be accepted."""
    provider, model = target.provider, target.model
    info = next((m for m in getattr(session, "_models", {}).get(provider, ()) if m.slug == model),
                None)  # fmt: skip
    rows = candidate_rows(provider, session.served(provider))
    if (row := next((r for r in rows if r.model == model), None)) is not None:
        return _row_efforts(row, info)
    facts = pricing.live_facts(provider, model)
    served = [e.name for e in info.efforts] if info is not None else None
    return list(effort_policy.supported_efforts(provider, facts.efforts if facts else (), served))


async def set_role(session: ChatSession, role: str, value: str) -> JSON:
    """One role's model, as the person picked it (`provider/model` or with `#effort`). With a
    proposal pending it edits the proposal and writes nothing."""
    if role not in SHOWN_ROLES:
        return _refused(copy.CREW_UNKNOWN_ROLE)
    try:
        target = parse_target(value)
    except ValueError:
        return _refused(copy.crew_bad_model(value))
    known = _efforts(session, target)
    # For the leader of a provider with no fixed levels, `/effort` checks the level itself.
    if target.effort and target.effort not in known and not (role == "main" and not known):
        return _refused(copy.crew_bad_model(value))
    ready, how = session.roles.ready(target.provider)
    if not ready:
        return _refused(copy.crew_not_ready(target.provider, how))
    kinds = pricing.input_types(target.provider, target.model)
    if role == "designer" and kinds is not None and "image" not in kinds:
        return _refused(copy.CREW_NEEDS_IMAGE)
    if role == "researcher" and not researcher_has_web(session.anatomy):
        return _refused(copy.CREW_NO_WEB)
    if session.crew_setup.proposal is not None:
        session.edit_proposal(role, target)
        return {"ok": True, "text": plain(copy.crew_proposal_edited(role, target.label))}
    if role == "main":
        reply = await session.run(f"/model {target.label}")
        ok = (session.provider.name, session.model) == (target.provider, target.model)
        if ok and (target.effort or session.effort):  # no level in the value: the default
            await session.run(f"/effort {target.effort or copy.EFFORT_DEFAULT}")
        return {"ok": ok, "text": plain(reply.text)}
    reply = session.assign_role(role, value.strip())
    return {"ok": not reply.failed, "text": plain(reply.text)}


def _pick(label: str | None) -> JSON | None:
    """One `provider/model#effort` in the words of the page."""
    spec = parse_target_label(label) if label else None
    if spec is None:
        return None
    return {
        "value": f"{spec.provider}/{spec.model}",
        "provider": spec.provider,
        "provider_label": copy.provider_label(spec.provider),
        "model": spec.model,
        "effort": spec.effort,
    }


def _alternative(alt: JSON) -> JSON:
    quota, quota_detail = copy.desktop_advise_quota(alt["quota"])
    return {
        "value": f"{alt['provider']}/{alt['model']}",
        "provider": alt["provider"],
        "provider_label": copy.provider_label(alt["provider"]),
        "name": alt["name"] or alt["model"],
        "fit": alt["role_fit"],
        "cost": copy.desktop_advise_cost(alt["cost"]),
        "quota": quota,
        "quota_detail": quota_detail,
        "share": copy.desktop_advise_share(alt["quota"]),
        "context": copy.desktop_advise_context(alt["context"]),
        "efforts": alt["efforts"],
        "suitable": not alt["refusal_code"],
        "notes": copy.desktop_advise_notes(
            alt["role_facts"],
            [d["code"] for d in alt["dependencies"]],
            regions=alt["limited_regions"],
        ),
    }


def _notices(found: Sequence[tuple[str, str, str]]) -> list[JSON]:
    return [{"role": role, "text": text, "slot": slot} for role, slot, text in dict.fromkeys(found)]


def panel(session: ChatSession, bundle: Mapping[str, Any]) -> JSON:
    """The evidence report as the Kadro page shows it. Nothing is ranked or chosen here: the
    rows keep the order of the report, and what is not known is said so."""
    working = session.crew_status() == "on"
    # A role nobody was picked for runs on the shared side-job model, when the settings name one.
    configured = session.roles.config.roles
    shared = SHARED_ROLE in configured
    report, draft = bundle["report"], bundle["draft"]
    current, evaluation = report["current"], bundle["evaluation"]
    chosen: JSON = draft["roles"] if bundle["draft_selected"] else {}
    changes = [c for c in evaluation["diff"]["changes"] if chosen and c["kind"] != "unchanged"]
    spares = [
        c for c in evaluation["diff"]["fallback_changes"] if chosen and c["kind"] != "unchanged"
    ]
    changed = [c["role"] for c in changes]
    replaced = {c["role"] for c in changes if c["kind"] == "changed"}
    rows: list[JSON] = []
    for role in SHOWN_ROLES:
        now = _pick(current["roles"].get(role))
        falls_back = shared and role != "main" and role not in (chosen or configured)
        rows.append(
            {
                "role": role,
                "now": now,
                "working": role == "main" or (working and now is not None),
                "now_spare": _pick(current["fallbacks"].get(role)),
                "draft": _pick(chosen.get(role)),
                "draft_spare": _pick(draft["fallbacks"].get(role)) if role in chosen else None,
                "changed": role in changed and not (falls_back and role not in configured),
                "shared": falls_back,
                "spare_changed": any(c["role"] == role for c in spares),
                "deltas": [
                    text
                    for t in evaluation["diff"]["tradeoffs"]
                    if t["role"] == role
                    and role in replaced
                    and (text := copy.desktop_advise_delta(t))
                ],
                "alternatives": [_alternative(a) for a in bundle["roles"][role]["alternatives"]],
            }
        )
    warned = bundle["apply_preview"]["warnings"]
    problems = [
        copy.desktop_advise_problem(p) for p in bundle["check"]["problems"] if p not in warned
    ]
    warnings = [copy.advise_warning(p) for p in warned]
    return {
        "saved": bool(current["has_crew"]),
        "roles": rows,
        "draft": {
            "roles": len(chosen),
            "changes": len({*changed, *(c["role"] for c in spares)}),
            "main_changed": "main" in changed,
            "only_main": changed == ["main"] and not spares,
            "can_apply": bundle["apply_preview"]["can_apply"],
            "problems": _notices(problems) if chosen else [],
            "warnings": _notices(warnings) if chosen else [],
        },
    }


def _measures_old() -> bool:
    try:
        return time.time() - capability.CACHE_FILE.stat().st_mtime > MEASURES_MAX_AGE
    except OSError:
        return True


async def advise_refresh(session: ChatSession) -> JSON:
    """Reads what the evidence stands on: model lists, plan windows and, once a day, the public
    benchmark table. Never a model call, so the page asks for it by itself. What cannot be read
    stays unknown."""
    wanted: list[Awaitable[object]] = [session.advice()]
    if _measures_old():
        wanted.append(capability.refresh_openrouter(timeout=MEASURES_TIMEOUT))
    await asyncio.gather(*wanted, return_exceptions=True)
    await session.roles.refresh_quota()
    return {
        "ok": True,
        "panel": panel(session, await session.advise_bundle()),
    }


def _answer(reply: CommandReply) -> JSON:
    return {"ok": not reply.failed, "text": plain(reply.text)}


async def apply(session: ChatSession) -> JSON:
    """Accept the proposal."""
    return _answer(await session.accept_crew())


async def advise(session: ChatSession, include_main: bool = False) -> JSON:
    """The shared deterministic evidence report (same contract as the CLI)."""
    return await session.advise_bundle(include_main=include_main)


async def advise_draft(session: ChatSession, role: str, value: str) -> JSON:
    """Set one role in the user's draft without writing settings."""
    role = role.strip()
    spec = parse_target_label(value)
    if role not in ROLE_ORDER or spec is None:
        return _refused(copy.ADVISE_USAGE)
    return await _draft(session, f"{role} {spec.label}")


async def advise_fallback(session: ChatSession, role: str, value: str) -> JSON:
    """Who stands in for a role of the draft when its quota runs out; no value: nobody."""
    role, value = role.strip(), value.strip()
    spec = parse_target_label(value)
    if role not in ROLE_ORDER or (value and spec is None):
        return _refused(copy.ADVISE_USAGE)
    return await _draft(session, f"fallback {role} {spec.label}" if spec else
                        f"fallback clear {role}")  # fmt: skip


async def advise_clear(session: ChatSession, role: str) -> JSON:
    """Takes one role out of the draft; no role: all of them."""
    role = role.strip()
    if role and role not in ROLE_ORDER:
        return _refused(copy.ADVISE_USAGE)
    return await _draft(session, f"clear {role}".strip())


async def advise_reset(session: ChatSession) -> JSON:
    """The draft back to the crew as it is saved: nothing is changed."""
    return await _draft(session, "reset")


async def _draft(session: ChatSession, words: str) -> JSON:
    """One change of the draft, through the terminal's own command. The page gets the new state
    with the answer."""
    reply = await session.run(f"/model advise draft {words}")
    ok = not reply.failed and reply.text != copy.ADVISE_USAGE
    out: JSON = {"ok": ok, "text": plain(reply.text), "data": reply.data}
    if reply.data is not None:
        out["panel"] = panel(session, reply.data)
    return out


async def advise_apply(session: ChatSession, include_main: bool = False) -> JSON:
    """Apply only the complete draft the user saw and selected."""
    suffix = " main" if include_main else ""
    reply = await session.run(f"/model advise apply{suffix}")
    ok = not reply.failed and reply.text != copy.ADVISE_USAGE
    text, data = plain(reply.text), reply.data
    out: JSON = {"ok": ok, "text": text, "data": data}
    if not ok and data is not None:  # refused with the fresh state: one sentence, not the panel
        stale = data["error"] == copy.ADVISE_STALE_PREVIEW
        out["text"] = copy.DESKTOP_ADVISE_STALE if stale else copy.DESKTOP_ADVISE_BLOCKED
        out["panel"] = panel(session, data)
    elif not ok and reply.text in (copy.ADVISE_NO_DRAFT, copy.ADVISE_EMPTY_DRAFT):
        out["text"] = copy.DESKTOP_ADVISE_EMPTY
    return out


def dismiss(session: ChatSession) -> JSON:
    return _answer(session.dismiss_crew())


def set_plan(session: ChatSession, provider: str, plan: str | None) -> JSON:
    return _answer(session.set_plan(provider, plan or None))


def off(session: ChatSession) -> JSON:
    return _answer(session.crew_off())
