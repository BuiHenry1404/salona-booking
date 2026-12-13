"""Direct truth-checked proposal submission pipeline for orchestrator propose_* tools.

`submit_proposal` serializes concurrent tool calls in the same turn under `lock`,
verifies grounding and slot availability against live MongoDB records, and persists
either Card #1 (`proposals.create_from_intent`) or Card #2+ (`proposals.append_next_request`).
"""
from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal

from langchain_core.messages import BaseMessage
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.salon.booking.grounding import (
    check_collisions,
    check_service_grounding,
    check_target_grounding,
    is_swap_conflict,
    is_valid_start_iso,
    proposed_response,
    queue_summary,
    queued_response,
    recent_turn_artifacts,
    refusal,
    service_names,
    time_grounded,
    utc_iso,
)
from app.agents.salon.booking.queue import RETIME_TTL, day_moment
from app.agents.salon.shared.context import SnapshotHolder
from app.core.clock import ensure_aware, to_local
from app.core.logging import get_logger
from app.core.vi_format import format_vi_datetime
from app.models.proposal import Proposal
from app.models.service import canonical_service_id
from app.models.user import User
from app.services.appointment import AppointmentService
from app.services.proposal import PendingProposalConflict, ProposalService, assembly_key
from app.services.proposal_validator import ProposalValidator

logger = get_logger(__name__)


async def _check_same_turn_replay(
    proposals: ProposalService,
    appts: AppointmentService,
    user: User,
    *,
    thread_id: str,
    turn_id: str,
    kind: str,
    intent_id: str,
    moment: dict | None,
    target_id: str | None,
) -> tuple[Proposal | None, list[dict], tuple[dict, dict] | None]:
    """Check if this turn already created Card #1 (replay or closed refusal before DB checks)."""
    existing = await proposals.find_by_commit_turn(user, thread_id=thread_id, turn_id=turn_id)
    if existing is None:
        return None, [], None

    existing = await proposals.get(user, str(existing.id), thread_id=thread_id)
    if existing is None:
        return None, [], refusal(
            turn_id, kind, "proposal_closed", at=moment, target_id=target_id, extra={"status": "missing"},
        )
    existing_queue = (existing.recovery.request.get("next_requests") if existing.recovery else []) or []

    if existing.intent_id == intent_id:
        if existing.status != "pending":
            return existing, existing_queue, refusal(
                turn_id, kind, "proposal_closed", at=moment, target_id=target_id, extra={"status": existing.status},
            )
        svc_names = await service_names(appts, existing.service_ids, target_id=existing.appointment_id)
        inherited = await queue_summary(appts, existing_queue)
        return existing, existing_queue, proposed_response(
            turn_id=turn_id, proposal=existing, svc_names=svc_names, inherited_summary=inherited,
        )

    if existing.status != "pending":
        return existing, existing_queue, refusal(
            turn_id, kind, "proposal_closed", at=moment, target_id=target_id, extra={"status": existing.status},
        )

    for idx, q in enumerate(existing_queue):
        if q.get("intent_id") == intent_id:
            svc_names = await service_names(appts, q.get("service_ids"), target_id=q.get("target_id"))
            at_dict = q.get("held") or q.get("previous_at")
            return existing, existing_queue, queued_response(
                turn_id=turn_id,
                after_proposal_id=str(existing.id),
                position=idx + 2,
                kind=q["kind"],
                at=at_dict,
                when=(at_dict or {}).get("spoken") or "",
                svc_names=svc_names,
                service_ids=list(q.get("service_ids") or []),
                target_id=q.get("target_id"),
                depends_on=q.get("depends_on"),
            )
    return existing, existing_queue, None


async def _check_assembly_replay(
    proposals: ProposalService,
    appts: AppointmentService,
    user: User,
    *,
    thread_id: str,
    turn_id: str,
    intent_id: str,
    kind: str,
    parsed_at: datetime | None,
    sids: list[str],
    target_id: str | None,
    target_appt,
    moment: dict | None,
) -> tuple[dict, dict] | None:
    """Idempotent replay lookup by deterministic assembly_key."""
    key = assembly_key(
        str(user.id), thread_id, intent_id, kind,
        parsed_at if kind != "cancel" else None,
        None if (kind == "move" and not sids) else sids,
        target_id,
        to_local(target_appt.start_at) if target_appt else None,
    )
    replay = await proposals.find_by_assembly_key(user, key, thread_id=thread_id)
    if replay is None:
        return None
    fresh = await proposals.get(user, str(replay.id), thread_id=thread_id)
    if fresh is not None and fresh.status == "pending":
        svc_names = await service_names(appts, fresh.service_ids, target_appt)
        inherited = await queue_summary(
            appts, (fresh.recovery.request.get("next_requests") if fresh.recovery else []),
        )
        return proposed_response(
            turn_id=turn_id, proposal=fresh, svc_names=svc_names, inherited_summary=inherited,
        )
    return refusal(
        turn_id, kind, "proposal_closed", at=moment, target_id=target_id,
        extra={"status": fresh.status if fresh else "missing"},
    )


async def _validate_candidate(
    validator: ProposalValidator,
    appts: AppointmentService,
    user: User,
    *,
    turn_id: str,
    kind: str,
    candidate: dict[str, Any],
    parsed_at: datetime | None,
    moment: dict | None,
    asked_at: datetime,
    target_id: str | None,
    target_appt,
    existing: Proposal | None,
    existing_queue: Sequence[dict],
    turn_committed_items: Sequence[dict],
    current_only: Sequence[dict],
) -> tuple[dict | None, str | None, tuple[dict, dict] | None]:
    """Validate candidate live against MongoDB, handling swap conflicts and dependent queuing."""
    freed_targets = [
        it["target_id"] for it in turn_committed_items
        if it.get("kind") in {"cancel", "move"} and it.get("target_id")
    ]
    checked = await validator.validate(user, candidate, asked_at=asked_at)
    depends_on: str | None = None
    if checked["status"] != "invalid":
        return checked, depends_on, None

    if checked["invalid_fields"] == ["held"] and checked.get("held_reason") == "slot_taken" and parsed_at is not None:
        own = await appts.own_covering(user, parsed_at, ignore_appointment_id=target_id)
        if kind == "move" and own is not None and is_swap_conflict(
            str(own.id), target_appt, turn_committed_items, current_only,
        ):
            return None, None, refusal(turn_id, kind, "swap_not_supported", at=moment, target_id=target_id)
        if existing is not None and freed_targets:
            rechecked = await validator.validate(
                user, candidate, asked_at=asked_at, ignore_appointment_ids=freed_targets,
            )
            if rechecked["status"] == "valid":
                checked = rechecked
                if own is not None:
                    blocker_q = next((q for q in existing_queue if q.get("target_id") == str(own.id)), None)
                    depends_on = blocker_q["intent_id"] if blocker_q and blocker_q.get("intent_id") else str(existing.id)
                else:
                    depends_on = str(existing.id)
        if checked["status"] == "invalid" and own is not None and str(own.id) in freed_targets:
            own = await appts.own_covering(
                user, parsed_at, ignore_appointment_id=target_id, ignore_appointment_ids=freed_targets,
            )
        if checked["status"] == "invalid" and own is not None and str(own.id) not in freed_targets:
            return None, None, refusal(
                turn_id, kind, "blocked_by_own_appointment",
                hint="Propose the cancel or move of that appointment first, then call this again.",
                at=moment, nearest=checked.get("nearest"), target_id=target_id,
                extra={"appointment_id": str(own.id)},
            )

    if checked["status"] == "invalid":
        err = checked.get("held_reason") or checked["invalid_fields"][0]
        return None, None, refusal(
            turn_id, kind, err, at=moment, nearest=checked.get("nearest"),
            target_id=target_id, extra={"details": checked},
        )
    return checked, depends_on, None


async def submit_proposal(
    *,
    db: AsyncIOMotorDatabase,
    user: User,
    thread_id: str,
    turn_id: str,
    asked_at: datetime,
    holder: SnapshotHolder,
    messages: Sequence[BaseMessage],
    kind: Literal["book", "move", "cancel"],
    start_at: str | None = None,
    service_ids: list[str] | None = None,
    target_id: str | None = None,
    lock: asyncio.Lock | None = None,
) -> tuple[dict, dict]:
    """Validate and persist a direct propose_* tool call under an optional per-turn lock."""
    proposals = ProposalService(db)
    appts = AppointmentService(db)
    validator = ProposalValidator(db)
    sids = [canonical_service_id(s) for s in (service_ids or [])] if kind != "cancel" else []

    # Pure synchronous checks before acquiring lock (0 awaits so parallel calls cannot overtake).
    parsed_at: datetime | None = None
    moment: dict | None = None
    if kind in {"book", "move"}:
        parsed_at = is_valid_start_iso(start_at)
        if parsed_at is None:
            return refusal(
                turn_id, kind, "unverified_time", target_id=target_id,
                hint="start_at must be an exact ISO 8601 datetime with timezone offset copied from parse_time.iso or hold_slot.held.iso (never spoken Vietnamese).",
            )
        moment = {"iso": parsed_at.isoformat(), "spoken": format_vi_datetime(parsed_at)}

    recent = recent_turn_artifacts(messages, turns=3)
    current_only = [a for a in recent if a.get("turn_id") == turn_id]

    if kind in {"book", "move"} and parsed_at is not None:
        ok_time, time_hint = time_grounded(recent, parsed_at)
        if not ok_time:
            return refusal(turn_id, kind, "unverified_time", hint=time_hint, at=moment, target_id=target_id)

    utc_part = utc_iso(parsed_at) if parsed_at else ""
    intent_id = hashlib.sha256(
        f"{turn_id}|{kind}|{target_id or ''}|{utc_part}|{','.join(sorted(sids))}".encode()
    ).hexdigest()[:24]

    async def _critical() -> tuple[dict, dict]:
        rev_doc = await proposals.active_retime_revision(user, thread_id=thread_id, now=asked_at, turn_id=turn_id)
        active_rev = rev_doc.to_context_dict() if rev_doc is not None else None

        # Step 1: reject if a non-expired pending/approving proposal from an earlier turn exists.
        live_any = await proposals.get_outstanding(user, thread_id=thread_id)
        if (
            live_any is not None
            and live_any.status in {"pending", "approving"}
            and (not live_any.recovery or live_any.recovery.commit_turn_id != turn_id)
        ):
            logger.warning("pending_proposal_exists_invariant", extra={"turn_id": turn_id, "proposal_id": str(live_any.id)})
            return refusal(turn_id, kind, "pending_proposal_exists", at=moment, target_id=target_id)

        # Step 2: same-turn replay/closed check before mutable DB checks.
        existing, existing_queue, same_turn_reply = await _check_same_turn_replay(
            proposals, appts, user, thread_id=thread_id, turn_id=turn_id,
            kind=kind, intent_id=intent_id, moment=moment, target_id=target_id,
        )
        if same_turn_reply is not None:
            return same_turn_reply

        # Step 3 & 4: target and service grounding against MongoDB + recent tool artifacts.
        target_appt, prev_moment, target_err = await check_target_grounding(
            appts, user, turn_id=turn_id, kind=kind, target_id=target_id,
            parsed_at=parsed_at, moment=moment, asked_at=asked_at,
            recent=recent, current_only=current_only, active_rev=active_rev,
        )
        if target_err is not None:
            return target_err

        svc_err = await check_service_grounding(
            appts, turn_id=turn_id, kind=kind, sids=sids, moment=moment,
            target_id=target_id, target_appt=target_appt, active_rev=active_rev,
            recent=recent, current_only=current_only, messages=messages,
        )
        if svc_err is not None:
            return svc_err

        candidate: dict[str, Any] = {
            "intent_id": intent_id,
            "kind": kind,
            "service_ids": sids,
            "service_wanted": bool(sids),
            "day": day_moment(parsed_at.date().isoformat()) if parsed_at else None,
            "held": moment,
            "target_id": target_id,
            "previous_at": prev_moment,
            "asks": [],
            "opened_turn_id": turn_id,
            "progress_turn_id": turn_id,
            "expires_at": (ensure_aware(asked_at) + RETIME_TTL).isoformat(),
        }

        # Step 5: deterministic assembly-key replay check.
        assembly_reply = await _check_assembly_replay(
            proposals, appts, user, thread_id=thread_id, turn_id=turn_id,
            intent_id=intent_id, kind=kind, parsed_at=parsed_at, sids=sids,
            target_id=target_id, target_appt=target_appt, moment=moment,
        )
        if assembly_reply is not None:
            return assembly_reply

        # Step 6: queue collision checks (duplicate_target / overlapping 60-min slot frame).
        turn_committed_items: list[dict] = []
        collision_items: list[dict] = []
        if existing is not None and existing.recovery is not None:
            turn_committed_items = [existing.recovery.request, *existing_queue]
            collision_items = list(turn_committed_items)
        elif active_rev is not None:
            collision_items = list(active_rev.get("next_requests") or [])

        collision_err = check_collisions(
            collision_items, turn_id=turn_id, kind=kind,
            target_id=target_id, parsed_at=parsed_at, moment=moment,
        )
        if collision_err is not None:
            return collision_err

        # Step 7: live ProposalValidator + dependent queue check.
        checked, depends_on, val_err = await _validate_candidate(
            validator, appts, user, turn_id=turn_id, kind=kind, candidate=candidate,
            parsed_at=parsed_at, moment=moment, asked_at=asked_at,
            target_id=target_id, target_appt=target_appt, existing=existing,
            existing_queue=existing_queue, turn_committed_items=turn_committed_items,
            current_only=current_only,
        )
        if val_err is not None or checked is None:
            return val_err  # type: ignore[return-value]

        # Step 8: persist Card #1 or append Card #2+ via `proposals` (Write Fence).
        svc_names = await service_names(appts, checked["service_ids"], target_appt)
        spoken = format_vi_datetime(to_local(datetime.fromisoformat(checked["start_at"])))

        if existing is None:
            inherited = list(active_rev["next_requests"]) if active_rev else []
            recovery = {
                "request": {**candidate, "next_requests": inherited},
                "commit_turn_id": turn_id,
                "dropped_reported": False,
            }
            try:
                proposal = await proposals.create_from_intent(
                    user, thread_id=thread_id, intent=candidate,
                    validated=checked, recovery=recovery, asked_at=asked_at,
                )
            except PendingProposalConflict:
                holder.mark_stale()
                return refusal(turn_id, kind, "pending_proposal_exists", at=moment, target_id=target_id)
            holder.mark_stale()
            if proposal.status != "pending":
                return refusal(
                    turn_id, kind, "proposal_closed", at=moment, target_id=target_id,
                    extra={"status": proposal.status},
                )
            inherited_summary = await queue_summary(
                appts, (proposal.recovery.request.get("next_requests") if proposal.recovery else []),
            )
            return proposed_response(
                turn_id=turn_id, proposal=proposal, svc_names=svc_names, inherited_summary=inherited_summary,
            )

        queued_item = {**candidate, "depends_on": depends_on} if depends_on else candidate
        updated = await proposals.append_next_request(
            user, str(existing.id), queued_item, thread_id=thread_id, commit_turn_id=turn_id,
        )
        holder.mark_stale()
        if updated is None:
            fresh = await proposals.get(user, str(existing.id), thread_id=thread_id)
            q_now = (fresh.recovery.request.get("next_requests") if (fresh and fresh.recovery) else []) or []
            if fresh is None or fresh.status != "pending" or not any(q.get("intent_id") == intent_id for q in q_now):
                return refusal(
                    turn_id, kind, "proposal_closed", at=moment, target_id=target_id,
                    extra={"status": fresh.status if fresh else "missing"},
                )
            updated = fresh
        q_list = (updated.recovery.request.get("next_requests") if updated.recovery else []) or []
        pos = next((i + 2 for i, q in enumerate(q_list) if q.get("intent_id") == intent_id), len(q_list) + 1)
        return queued_response(
            turn_id=turn_id,
            after_proposal_id=str(existing.id),
            position=pos,
            kind=kind,
            at={"iso": checked["start_at"], "spoken": spoken},
            when=spoken,
            svc_names=svc_names,
            service_ids=list(checked["service_ids"] or []),
            target_id=target_id,
            depends_on=depends_on,
        )

    if lock is not None:
        async with lock:
            return await _critical()
    return await _critical()
