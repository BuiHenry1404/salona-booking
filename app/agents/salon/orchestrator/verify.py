"""Zero-LLM finalize_reply node, deterministic code_fallback_reply, and pre-write slot helpers."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from langchain_core.callbacks.manager import adispatch_custom_event
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langgraph.runtime import Runtime
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.salon.booking.queue import evaluate_option_b_drop_notice
from app.agents.salon.orchestrator.state import SalonContext, SalonGraphState
from app.agents.salon.shared.artifacts import (
    current_artifacts,
    is_verify_hint,
    turn_openers,
)
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.shared.templates import card_fallback_reply
from app.core.clock import ensure_aware
from app.models.proposal import Proposal
from app.models.service import canonical_service_id
from app.models.user import User
from app.services.appointment import AppointmentService
from app.services.proposal import ProposalService
from app.services.service_catalog import ServiceCatalogService


async def emit_custom_event(name: str, data: dict[str, Any]) -> None:
    """Dispatch a LangGraph custom event, ignoring RuntimeError when no parent run exists."""
    try:
        await adispatch_custom_event(name, data)
    except RuntimeError:
        pass


def _is_ascii_digits(s: str) -> bool:
    return bool(s) and all("0" <= ch <= "9" for ch in s)


def has_machine_timestamp(text: str) -> bool:
    """Pure-Python (0-regex) detector for ISO dates (YYYY-MM-DD / YYYY-MM-DDTHH:MM) or HH:MM:SS."""
    n = len(text)
    for i in range(n):
        if i + 10 <= n and text[i + 4] == "-" and text[i + 7] == "-":
            y, m, d = text[i:i + 4], text[i + 5:i + 7], text[i + 8:i + 10]
            if _is_ascii_digits(y) and _is_ascii_digits(m) and _is_ascii_digits(d):
                if 1 <= int(m) <= 12 and 1 <= int(d) <= 31:
                    return True
        if i + 8 <= n and text[i + 2] == ":" and text[i + 5] == ":":
            hh, mm, ss = text[i:i + 2], text[i + 3:i + 5], text[i + 6:i + 8]
            if _is_ascii_digits(hh) and _is_ascii_digits(mm) and _is_ascii_digits(ss):
                if int(hh) <= 23 and int(mm) <= 59 and int(ss) <= 59:
                    return True
    return False


def _utc_iso(value: str) -> str:
    return ensure_aware(datetime.fromisoformat(value)).astimezone(timezone.utc).isoformat()


def _current_turn_start(messages: Sequence[BaseMessage]) -> int:
    openers = turn_openers(messages)
    return openers[-1] if openers else 0


def _clean_turn_messages(
    messages: Sequence[BaseMessage],
    *,
    drop_draft: bool,
    drop_hints: bool,
    drop_tail: BaseMessage | None = None,
) -> list[BaseMessage]:
    """Snapshot-filter broken drafts (empty/invalid_tool_calls) and legacy verify hints in this turn."""
    start = _current_turn_start(messages)
    prefix = list(messages[:start])
    kept: list[BaseMessage] = []
    for m in messages[start:]:
        if drop_hints and is_verify_hint(m):
            continue
        if drop_draft and isinstance(m, AIMessage) and (not m.tool_calls or m is drop_tail):
            continue
        kept.append(m)
    return prefix + kept


async def _live_pending(db: AsyncIOMotorDatabase, context: SalonContext) -> Proposal | None:
    return await ProposalService(db).get_live_pending(context.user_id, thread_id=context.thread_id)


async def _active_retime_dict(db: AsyncIOMotorDatabase, context: SalonContext) -> dict | None:
    rev_doc = await ProposalService(db).active_retime_revision(
        context.user_id, thread_id=context.thread_id, now=context.asked_at, turn_id=context.turn_id,
    )
    return rev_doc.to_context_dict() if rev_doc is not None else None


async def _resolve_service_info(
    db: AsyncIOMotorDatabase,
    *,
    live: Proposal | None,
    retime_revision: dict | None,
) -> tuple[dict[str, str], list[str], list[tuple[int, int]]]:
    """Resolve names and verified VND price ranges for live card, queue, target appointment, and revision."""
    needed: set[str] = set()
    pending_sids: list[str] = []
    if live is not None:
        if live.service_ids:
            pending_sids = [canonical_service_id(s) for s in live.service_ids]
        elif live.appointment_id:
            target = await AppointmentService(db).get_by_id(live.appointment_id)
            if target:
                pending_sids = [canonical_service_id(s) for s in target.service_ids]
        needed.update(pending_sids)
        for q in (live.recovery.request.get("next_requests") if live.recovery else []) or []:
            needed.update(canonical_service_id(s) for s in (q.get("service_ids") or []))
    if retime_revision:
        needed.update(canonical_service_id(s) for s in (retime_revision.get("service_ids") or []))
        for q in retime_revision.get("next_requests") or []:
            needed.update(canonical_service_id(s) for s in (q.get("service_ids") or []))
    found = await ServiceCatalogService(db).lookup_by_ids(list(needed)) if needed else {}
    names = {sid: svc.name for sid, svc in found.items()}
    ranges = [(svc.price_min, svc.price_max) for svc in found.values()]
    return names, [names[s] for s in pending_sids if s in names], ranges


_UNAVAIL_FIND_STATUSES = frozenset({
    "taken", "yours", "off_grid", "outside_hours", "closed_day", "time_passed", "past_time",
})
_UNAVAIL_PROPOSAL_REASONS = frozenset({
    "slot_taken", "blocked_by_own_appointment", "off_grid", "outside_hours", "closed_day", "past_time",
})


def unavailable_slots_for_turn(messages: Sequence[BaseMessage], turn_id: str) -> list[dict[str, str]]:
    """Collect checked/refused unavailable slots in `turn_id`, excluding free/held/proposed/queued slots."""
    if not turn_id:
        return []
    safe_isos: set[str] = set()
    raw_unavail: list[tuple[str, str, str]] = []
    for m in messages:
        if not isinstance(m, ToolMessage) or not isinstance(m.artifact, dict) or m.artifact.get("turn_id") != turn_id:
            continue
        art = m.artifact
        if art.get("stale") or art.get("error"):
            continue
        dom = art.get("domain")
        if dom == "appointment":
            for entry in art.get("results", []):
                if (
                    not isinstance(entry, dict)
                    or entry.get("error")
                    or entry.get("stale")
                    or entry.get("status", "success") != "success"
                ):
                    continue
                st, data = entry.get("source_tool"), entry.get("result") or {}
                if not isinstance(data, dict) or data.get("error") or data.get("stale"):
                    continue
                if st == "hold_slot" and isinstance(data.get("held"), dict) and data["held"].get("iso"):
                    safe_isos.add(_utc_iso(data["held"]["iso"]))
                elif st == "find_free_slots":
                    for sl in data.get("slots") or []:
                        if isinstance(sl, dict) and sl.get("iso"):
                            safe_isos.add(_utc_iso(sl["iso"]))
                    asked = data.get("asked")
                    asked_st = data.get("asked_status")
                    if isinstance(asked, dict) and asked.get("iso"):
                        if asked_st == "free":
                            safe_isos.add(_utc_iso(asked["iso"]))
                        elif asked_st in _UNAVAIL_FIND_STATUSES:
                            raw_unavail.append((_utc_iso(asked["iso"]), asked.get("spoken", asked["iso"]), asked_st))
        elif dom == "proposal":
            status = art.get("status")
            at = art.get("at")
            if status in {"proposed", "queued"} and art.get("kind") in {"book", "move"} and isinstance(at, dict) and at.get("iso"):
                safe_isos.add(_utc_iso(at["iso"]))
            elif status == "refused":
                reason = art.get("reason")
                if reason in _UNAVAIL_PROPOSAL_REASONS and isinstance(at, dict) and at.get("iso"):
                    raw_unavail.append((_utc_iso(at["iso"]), at.get("spoken", at["iso"]), reason))

    seen_u: set[str] = set()
    unavailable_slots: list[dict[str, str]] = []
    for uk, spoken, reason in raw_unavail:
        if uk in safe_isos or uk in seen_u:
            continue
        seen_u.add(uk)
        unavailable_slots.append({"when": spoken, "reason": reason})
    return unavailable_slots


def _fallback_hints_from_turn(messages: Sequence[BaseMessage], turn_id: str) -> tuple[list[str], list[str]]:
    nearest: list[str] = []
    qfields: list[str] = []
    for art in current_artifacts(messages, turn_id):
        if art.get("domain") == "proposal" and art.get("status") == "refused":
            for sl in art.get("nearest") or []:
                sp = sl.get("spoken") if isinstance(sl, dict) else None
                if sp and sp not in nearest:
                    nearest.append(sp)
            if art.get("reason") == "unverified_time" and "time" not in qfields:
                qfields.append("time")
            if art.get("reason") == "service_needs_clarification" and "service" not in qfields:
                qfields.append("service")
        elif art.get("subagent_status") == "need_info":
            for qf in art.get("question_fields") or []:
                if isinstance(qf, str) and qf not in qfields:
                    qfields.append(qf)
    return nearest[:3], qfields


async def code_fallback_reply(
    db: AsyncIOMotorDatabase,
    holder: SnapshotHolder,
    state: dict[str, Any],
    context: SalonContext,
) -> str:
    """Shared deterministic fallback for finalize_reply, ContentFilterMiddleware, HistorySummaryMiddleware, and turn/run.py."""
    snapshot = await holder.current()
    address = snapshot.customer.address_phrase
    live = await _live_pending(db, context)
    retime_rev = await _active_retime_dict(db, context)
    catalog_names, pending_snames, _ = await _resolve_service_info(
        db, live=live, retime_revision=retime_rev,
    )
    queued_summaries: list[str] = []
    if live is not None and live.recovery:
        action_vi = {"book": "đặt lịch", "move": "dời lịch", "cancel": "huỷ lịch"}
        for q in live.recovery.request.get("next_requests") or []:
            when = (q.get("held") or q.get("previous_at") or {}).get("spoken") or ""
            label = action_vi.get(q.get("kind", "book"), "đặt lịch")
            queued_summaries.append(f"{label} {when}".strip())
    nearest, qfields = _fallback_hints_from_turn(state.get("messages", []), context.turn_id)
    notices = list(state.get("dropped_notices") or [])
    opt_b = evaluate_option_b_drop_notice(
        retime_rev,
        state.get("messages", []),
        turn_id=context.turn_id,
        address=address,
        catalog_names=catalog_names,
    )
    if opt_b:
        notices.append(opt_b)
    return card_fallback_reply(
        live,
        service_names=pending_snames,
        address=address,
        today=snapshot.today,
        queued_summaries=queued_summaries,
        nearest=nearest,
        question_fields=qfields,
        drop_notices=notices,
    )


def build_finalize_reply_node(
    db: AsyncIOMotorDatabase,
    user: User | None = None,
    holder: SnapshotHolder | None = None,
):
    """Build zero-LLM LangGraph finalize_reply node for SalonGraph."""

    async def finalize_reply(state: SalonGraphState, runtime: Runtime[SalonContext]) -> dict[str, Any]:
        ctx = runtime.context
        active_holder = ctx.holder or holder
        if active_holder is None:
            raise ValueError("finalize_reply requires holder on SalonContext or constructor")
        messages = list(state.get("messages", []))
        last = messages[-1] if messages else None

        has_valid_reply = (
            isinstance(last, AIMessage)
            and not last.tool_calls
            and not getattr(last, "invalid_tool_calls", None)
            and bool((last.text or "").strip())
        )
        if has_valid_reply:
            if last.additional_kwargs.get("salon_source") == "code":
                return {}
            snapshot = await active_holder.current()
            notices = list(state.get("dropped_notices") or [])
            if snapshot.retime_revision is not None:
                opt_b = evaluate_option_b_drop_notice(
                    snapshot.retime_revision.to_context_dict(),
                    messages,
                    turn_id=ctx.turn_id,
                    address=snapshot.customer.address_phrase,
                    catalog_names={sp.service_id: sp.name for sp in snapshot.service_prices},
                )
                if opt_b:
                    notices.append(opt_b)
            if not notices:
                return {}
            suffix = f"\n\n{' '.join(notices)}"
            await emit_custom_event("salon_token", {"text": suffix})
            updated = last.model_copy(update={"content": f"{last.text.strip()}{suffix}"})
            return {"messages": [*messages[:-1], updated]}

        await emit_custom_event("salon_stream_reset", {})
        fallback = await code_fallback_reply(db, active_holder, state, ctx)
        cleaned = _clean_turn_messages(messages, drop_draft=True, drop_hints=True, drop_tail=last)
        return {
            "messages": [
                *cleaned,
                AIMessage(
                    content=fallback,
                    id=f"reply-{ctx.turn_id}",
                    additional_kwargs={"salon_source": "code"},
                ),
            ],
        }

    return finalize_reply
