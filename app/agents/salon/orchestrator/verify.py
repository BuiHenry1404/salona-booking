"""Standard LangGraph verify_reply node: non-NLP checks + scan_money + Conditional LLM Truth Verifier (Spec v1.14 §3.3.4)."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any, Literal

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langgraph.runtime import Runtime
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field

from app.agents.llm import build_chat_model
from app.agents.salon.booking.queue import evaluate_option_b_drop_notice
from app.agents.salon.orchestrator.state import SalonContext, SalonGraphState
from app.agents.salon.shared.artifacts import (
    VERIFY_HINT_MARK,
    current_artifacts,
    is_verify_hint,
    recent_artifacts,
    turn_openers,
)
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.shared.ledger import TurnLedger
from app.agents.salon.shared.templates import card_fallback_reply
from app.agents.salon.shared.text_scan import scan_money
from app.agents.salon.subagents.dispatch import (
    extract_content_filter_info,
    is_content_filter,
)
from app.core.clock import ensure_aware, to_local
from app.core.logging import get_logger
from app.core.vi_format import format_vi_datetime
from app.models.proposal import Proposal
from app.models.service import canonical_service_id
from app.models.user import User
from app.services.appointment import AppointmentService
from app.services.proposal import ProposalService
from app.services.service_catalog import ServiceCatalogService

logger = get_logger(__name__)

VerifierCode = Literal["claims_completed", "claims_card_missing", "false_availability"]

VERIFY_CODES = (
    "bad_tool_call",
    "empty",
    "machine_timestamp",
    "unknown_price",
    "claims_completed",
    "claims_card_missing",
    "false_availability",
)

DEFAULT_VERIFY_HINT = "Fix the listed issue using only verified facts and natural spoken Vietnamese."

REWRITE_DIRECTLY_HINT = (
    "The customer has not seen the rejected draft; rewrite directly as a fresh reply "
    "without apologizing for the correction."
)

VERIFY_HINTS: dict[str, str] = {
    "bad_tool_call": "Your last tool call had invalid JSON arguments. Call the tool with valid arguments or reply directly in plain Vietnamese.",
    "empty": "Write a short, polite plain-text Vietnamese reply answering the customer.",
    "machine_timestamp": "Do not output raw ISO dates, ISO timestamps, or HH:MM:SS. Use natural spoken Vietnamese times.",
    "unknown_price": "Report only verified VND price ranges returned by service_task in recent turns. Fix or remove any unverified price.",
    "claims_completed": (
        "The booking, move, or cancel is NOT completed yet—only a pending proposal exists. "
        "Present it clearly in natural Vietnamese as a proposal awaiting the customer's confirmation "
        "(without English UI loanwords like 'card' or 'button'), never stating it is already finished."
    ),
    "claims_card_missing": (
        "No confirmation proposal exists yet. If the customer's booking, move, or cancel request already has verified "
        "details, call propose_book, propose_move, or propose_cancel now instead of deleting the confirmation wording; "
        "otherwise remove any booking or confirmation claim and ask for the missing detail."
    ),
    "false_availability": (
        "Do not claim an unavailable or off-grid slot is free. State honestly why that exact time is unavailable "
        "and offer only verified free alternatives."
    ),
}


class TruthVerdict(BaseModel):
    ok: bool = Field(description="True if BOT_REPLY complies with all 3 truth rules against DB_STATE.")
    violation: VerifierCode | None = Field(default=None, description="Which truth rule was violated, or null if ok=true.")
    offending_phrase: str | None = Field(default=None, description="Exact Vietnamese phrase from BOT_REPLY that violated the rule, or null if ok=true.")


VERIFIER_SYSTEM_PROMPT = """You are a strict factual truth-verifier for a Vietnamese nail and hair salon receptionist bot.
Compare BOT_REPLY against the authoritative DB_STATE JSON and check ONLY these 3 rules:

1. claims_completed: BOT_REPLY tells the customer that a booking, move, or cancellation is already confirmed, scheduled, moved, or cancelled while DB_STATE.approved is null.
   - IMPORTANT: If DB_STATE.pending_card is NOT null and BOT_REPLY clearly frames the action as a PROPOSAL / REQUEST / CARD waiting for the customer to press a button (for example creating a proposal/card and asking the customer to press confirm), that is OK (ok=true).
   - IMPORTANT: If BOT_REPLY says a booking/move/cancel is already done as a completed verb before mentioning a button, mark ok=false with violation="claims_completed" because elderly customers may misread it as already done.
   - Polite acknowledgements that do NOT claim a booking/move/cancel happened (or future phrasing about sending a card once the customer chooses a time) are OK (ok=true).

2. claims_card_missing: BOT_REPLY tells the customer to press a button on a confirmation card, or says a proposal/card was created, while DB_STATE.pending_card is null.
   - Future/conditional phrasing or unrelated mentions (such as paying by card) are OK (ok=true).

3. false_availability: BOT_REPLY claims that an exact slot listed in DB_STATE.unavailable_slots is available, free, or bookable.
   - Saying that exact slot is NOT free or off the 15-minute grid and offering nearby free slots instead is OK (ok=true).

Do NOT penalize style, wording, formatting, or anything outside these 3 rules."""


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
) -> list[BaseMessage]:
    """Snapshot-filter rejected drafts (including invalid_tool_calls) and verify hints in this turn."""
    start = _current_turn_start(messages)
    prefix = list(messages[:start])
    kept: list[BaseMessage] = []
    for m in messages[start:]:
        if drop_hints and is_verify_hint(m):
            continue
        if drop_draft and isinstance(m, AIMessage) and not m.tool_calls:
            # Strips both rejected plain-text drafts AND AIMessages with invalid_tool_calls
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
    found = await ServiceCatalogService(db).find_by_ids(list(needed)) if needed else {}
    names = {sid: svc.name for sid, svc in found.items()}
    ranges = [(svc.price_min, svc.price_max) for svc in found.values()]
    return names, [names[s] for s in pending_sids if s in names], ranges


def _recent_price_ranges(messages: Sequence[BaseMessage], turn_id: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for art in recent_artifacts(messages, turn_id, turns=3):
        if art.get("domain") != "service":
            continue
        for entry in art.get("results", []):
            tool = entry.get("source_tool")
            data = entry.get("result") or {}
            if tool == "get_service" and isinstance(data.get("service"), dict):
                s = data["service"]
                if isinstance(s.get("price_min"), int) and isinstance(s.get("price_max"), int):
                    ranges.append((s["price_min"], s["price_max"]))
            elif tool in {"search_services", "list_services"}:
                for s in data.get("services") or []:
                    if isinstance(s, dict) and isinstance(s.get("price_min"), int) and isinstance(s.get("price_max"), int):
                        ranges.append((s["price_min"], s["price_max"]))
    return ranges


def _deterministic_checks(
    last: BaseMessage | None,
    allowed_ranges: Sequence[tuple[int, int]],
) -> tuple[list[str], dict[str, list[str]]]:
    codes: list[str] = []
    offending: dict[str, list[str]] = {}
    if not isinstance(last, AIMessage):
        return ["empty"], {"empty": ["missing_reply"]}
    if getattr(last, "invalid_tool_calls", None):
        codes.append("bad_tool_call")
        offending["bad_tool_call"] = [str(c.get("name") or "tool") for c in last.invalid_tool_calls]
    text = (last.text or "").strip()
    if not text:
        codes.append("empty")
        offending["empty"] = ["empty"]
        return codes, offending
    if has_machine_timestamp(text):
        codes.append("machine_timestamp")
        offending["machine_timestamp"] = ["iso_or_hhmmss"]
    bad_prices = [
        str(amount)
        for amount in scan_money(text)
        if not any(lo <= amount <= hi for lo, hi in allowed_ranges)
    ]
    if bad_prices:
        codes.append("unknown_price")
        offending["unknown_price"] = bad_prices
    return codes, offending


def should_run_verifier(
    *,
    messages: Sequence[BaseMessage],
    turn_id: str,
    pending: Proposal | None,
    pending_outcome: dict | None,
) -> bool:
    if pending is not None or pending_outcome is not None:
        return True
    for m in messages:
        if isinstance(m, ToolMessage) and isinstance(m.artifact, dict) and m.artifact.get("turn_id") == turn_id:
            if m.artifact.get("domain") in {"appointment", "proposal"}:
                return True
    return False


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


def build_verifier_state(
    *,
    pending: Proposal | None,
    approved: dict | None,
    messages: Sequence[BaseMessage],
    turn_id: str,
    catalog_names: dict[str, str],
    pending_service_names: Sequence[str] | None = None,
) -> dict[str, Any]:
    pending_card: dict[str, Any] | None = None
    if pending is not None:
        snames = (
            list(pending_service_names)
            if pending_service_names is not None
            else [
                catalog_names[canonical]
                for s in (pending.service_ids or [])
                if (canonical := canonical_service_id(s)) in catalog_names
            ]
        )
        queued_rows = (pending.recovery.request.get("next_requests") if pending.recovery else []) or []
        queued = [
            {
                "kind": q.get("kind"),
                "when": (q.get("held") or q.get("previous_at") or {}).get("spoken"),
                "services": [
                    catalog_names[canonical]
                    for s in (q.get("service_ids") or [])
                    if (canonical := canonical_service_id(s)) in catalog_names
                ],
            }
            for q in queued_rows
        ]
        pending_card = {
            "kind": pending.kind,
            "when": format_vi_datetime(to_local(pending.start_at)),
            "previous_at": format_vi_datetime(to_local(pending.target_snapshot.start_at)) if pending.target_snapshot else None,
            "services": snames,
            "queued": queued,
        }

    return {
        "approved": approved,
        "pending_card": pending_card,
        "unavailable_slots": unavailable_slots_for_turn(messages, turn_id),
    }


async def verify_reply_truth(
    reply: str,
    *,
    db: AsyncIOMotorDatabase,
    user_id: str,
    pending: Proposal | None,
    approved: dict | None,
    messages: Sequence[BaseMessage],
    turn_id: str,
    catalog_names: dict[str, str],
    pending_service_names: Sequence[str] | None = None,
    pending_outcome: dict | None = None,
    model=None,
) -> tuple[list[str], dict[str, list[str]], bool]:
    """Run Conditional LLM Truth Verifier. Returns (codes, offending, infra_failed)."""
    if not should_run_verifier(messages=messages, turn_id=turn_id, pending=pending, pending_outcome=pending_outcome):
        return [], {}, False

    db_state = build_verifier_state(
        pending=pending,
        approved=approved,
        messages=messages,
        turn_id=turn_id,
        catalog_names=catalog_names,
        pending_service_names=pending_service_names,
    )
    payload = f"DB_STATE:\n{json.dumps(db_state, ensure_ascii=False)}\n\nBOT_REPLY:\n{reply}"

    try:
        from app.agents.salon.orchestrator.middleware.budget import consume_llm_budget

        await consume_llm_budget(db, user_id)
        llm = model or build_chat_model(tags=["verifier"], streaming=False, max_retries=0, timeout=8)
        structured = llm.with_structured_output(TruthVerdict)
        verdict = await asyncio.wait_for(
            structured.ainvoke([SystemMessage(content=VERIFIER_SYSTEM_PROMPT), HumanMessage(content=payload)]),
            timeout=10.0,
        )
    except Exception as exc:
        if is_content_filter(exc):
            info = extract_content_filter_info(exc)
            logger.warning(
                "model_filtered",
                extra={
                    "category": "content_filter",
                    "model": "verifier",
                    "stage": info.stage,
                    "triggers": list(info.triggers),
                    "retried": False,
                },
            )
        else:
            logger.warning("truth_verifier_failed", extra={"turn_id": turn_id, "error": f"{type(exc).__name__}: {exc}"})
        return ["verifier_error"], {"verifier_error": [type(exc).__name__]}, True

    if not isinstance(verdict, TruthVerdict):
        return ["verifier_error"], {"verifier_error": ["schema_invalid"]}, True

    if verdict.ok:
        return [], {}, False
    code = verdict.violation or "claims_completed"
    off = {code: [verdict.offending_phrase]} if verdict.offending_phrase else {code: [reply[:100]]}
    return [code], off, False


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
    """Shared deterministic fallback for verify_reply, ContentFilterMiddleware, HistorySummaryMiddleware, and turn/run.py."""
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


def build_verify_reply_node(
    db: AsyncIOMotorDatabase,
    user: User | None = None,
    holder: SnapshotHolder | None = None,
    *,
    verifier_model=None,
):
    """Build standard LangGraph verify_reply node for SalonGraph."""

    async def verify_reply(state: SalonGraphState, runtime: Runtime[SalonContext]) -> dict[str, Any]:
        ctx = runtime.context
        active_holder = ctx.holder or holder
        if active_holder is None:
            raise ValueError("verify_reply requires holder on SalonContext or constructor")
        messages = list(state.get("messages", []))
        last = messages[-1] if messages else None

        # Step 0: short-circuit code-sourced replies (ContentFilterMiddleware / HistorySummaryMiddleware)
        if isinstance(last, AIMessage) and last.additional_kwargs.get("salon_source") == "code":
            cleaned = _clean_turn_messages(messages, drop_draft=False, drop_hints=True)
            return {"messages": cleaned, "verify_route": "done"}

        live = await _live_pending(db, ctx)
        retime_rev = await _active_retime_dict(db, ctx)
        catalog_names, pending_snames, db_ranges = await _resolve_service_info(
            db, live=live, retime_revision=retime_rev,
        )
        allowed_ranges = _recent_price_ranges(messages, ctx.turn_id) + db_ranges

        # Step 1: pure non-NLP deterministic checks (empty, bad_tool_call, machine_timestamp, scan_money)
        codes, offending = _deterministic_checks(last, allowed_ranges)
        infra_failed = False

        # Step 2: Conditional LLM Truth Verifier (booking/availability turns only)
        if not codes and isinstance(last, AIMessage):
            approved = None
            rec = await TurnLedger(db).decision_for_turn(user_id=ctx.user_id, thread_id=ctx.thread_id, turn_id=ctx.turn_id)
            if rec and rec.decision and rec.decision.outcome == "approved":
                approved = {
                    "kind": rec.decision.kind,
                    "when": rec.decision.at.spoken,
                    "services": [],
                }
            codes, offending, infra_failed = await verify_reply_truth(
                last.text.strip(),
                db=db,
                user_id=ctx.user_id,
                pending=live,
                approved=approved,
                messages=messages,
                turn_id=ctx.turn_id,
                catalog_names=catalog_names,
                pending_service_names=pending_snames,
                pending_outcome=rec.decision.model_dump(mode="json") if (rec and rec.decision) else None,
                model=verifier_model,
            )

        # Step 3: Retry once (verify_retries == 0) OR fail-closed fallback OR pass with drop notices
        if codes:
            from app.agents.salon.orchestrator.middleware.budget import has_llm_budget

            can_retry = (
                not infra_failed
                and state.get("verify_retries", 0) == 0
                and await has_llm_budget(db, ctx.user_id)
            )
            if can_retry:
                hints = [
                    VERIFY_HINTS["claims_card_missing"]
                    if (c == "claims_completed" and live is None)
                    else VERIFY_HINTS.get(c, DEFAULT_VERIFY_HINT)
                    for c in codes
                ]
                hint_text = " ".join([*dict.fromkeys(hints), REWRITE_DIRECTLY_HINT])
                hint_payload = json.dumps(
                    {"violations": codes, "offending": offending, "hint": hint_text},
                    ensure_ascii=False,
                )
                cleaned = _clean_turn_messages(messages, drop_draft=True, drop_hints=True)
                hint_msg = HumanMessage(
                    content=hint_payload,
                    id=f"verify-hint-{ctx.turn_id}",
                    additional_kwargs={VERIFY_HINT_MARK: list(codes)},
                )
                return {
                    "messages": [*cleaned, hint_msg],
                    "verify_retries": 1,
                    "verify_route": "retry",
                }

            fallback = await code_fallback_reply(db, active_holder, state, ctx)
            cleaned = _clean_turn_messages(messages, drop_draft=True, drop_hints=True)
            return {
                "messages": [
                    *cleaned,
                    AIMessage(content=fallback, id=f"reply-{ctx.turn_id}", additional_kwargs={"salon_source": "code"}),
                ],
                "verify_route": "done",
            }

        # Pass: strip any VERIFY_HINT_MARK and append dropped / Option B notices if any
        snapshot = await active_holder.current()
        notices = list(state.get("dropped_notices") or [])
        opt_b = evaluate_option_b_drop_notice(
            retime_rev,
            messages,
            turn_id=ctx.turn_id,
            address=snapshot.customer.address_phrase,
            catalog_names=catalog_names,
        )
        if opt_b:
            notices.append(opt_b)
        cleaned = _clean_turn_messages(messages, drop_draft=False, drop_hints=True)
        if notices and cleaned and isinstance(cleaned[-1], AIMessage):
            tail = cleaned[-1]
            cleaned[-1] = tail.model_copy(update={"content": f"{tail.text.strip()}\n\n{' '.join(notices)}"})
        return {"messages": cleaned, "verify_route": "done"}

    return verify_reply
