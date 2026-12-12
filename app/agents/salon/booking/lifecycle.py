"""Reconcile checkpoint requests with scoped Mongo proposals without repeating decisions."""
import asyncio
import hashlib
import json
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from langchain_core.messages import BaseMessage, ToolMessage
from pydantic import TypeAdapter

from app.agents.salon.booking.contracts import QueuedBookingRequest
from app.agents.salon.booking.controller import BookingIntentController, _day_moment
from app.agents.salon.orchestrator.state import SalonState
from app.agents.salon.shared.artifacts import grounded_service_rows
from app.agents.salon.shared.context import pending_view
from app.agents.salon.shared.schemas import Moment, PendingOutcome, PromotionFailure
from app.agents.salon.turn.ledger import TurnLedger
from app.core.clock import ensure_aware, to_local
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.slots import booking_slot_keys, quantize
from app.core.vi_format import format_vi_datetime
from app.models.proposal import Proposal
from app.models.service import canonical_service_id
from app.models.user import User
from app.services.appointment import AppointmentService
from app.services.proposal import PendingProposalConflict, ProposalService, assembly_key
from app.services.proposal_validator import ProposalValidator

logger = get_logger(__name__)


class _ResolvedRequest(QueuedBookingRequest):
    next_requests: list[QueuedBookingRequest]


_REQUEST = TypeAdapter(_ResolvedRequest)

_KIND_VI = {"book": "đặt lịch", "move": "đổi lịch", "cancel": "hủy lịch"}


def _digest(intent: dict | None) -> str:
    encoded = json.dumps(intent, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _stored_request(proposal: Proposal) -> dict | None:
    if proposal.recovery is None:
        return None
    return {**proposal.recovery.request, "status": "collecting", "blocked_by_proposal_id": None}


def request_key(intent: dict, user: User, thread_id: str) -> str | None:
    if BookingIntentController.missing(intent):
        return None
    return assembly_key(
        str(user.id), thread_id, intent["intent_id"], intent["kind"],
        datetime.fromisoformat(intent["held"]["iso"]) if intent["held"] else None,
        intent["service_ids"], intent["target_id"],
        datetime.fromisoformat(intent["previous_at"]["iso"]) if intent["previous_at"] else None,
    )


def invariant_conflict(intent: dict | None) -> dict:
    return {"booking_intent": intent,
            "booking_commit_result": {"status": "rejected", "code": "proposal_invariant_conflict"}}


def _utc_iso(value: str | datetime) -> str:
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    return ensure_aware(dt).astimezone(timezone.utc).isoformat()


def _recent_turn_artifacts(messages: Sequence[BaseMessage], turn_id: str, turns: int = 3) -> list[dict]:
    """Artifacts from this customer turn + the previous (turns - 1) customer turns (Spec §3.2.2)."""
    # Deferred import avoids an import cycle with orchestrator.middleware.turn_commit (removed in Task 5).
    from app.agents.salon.orchestrator.middleware.turns import turn_openers

    openers = turn_openers(messages)
    start = openers[-min(turns, len(openers))] if openers else 0
    window = messages[start:]
    return [
        m.artifact
        for m in window
        if isinstance(m, ToolMessage)
        and m.status == "success"
        and isinstance(m.artifact, dict)
        and not m.artifact.get("error")
        and not m.artifact.get("stale")
    ]


def _refusal(
    turn_id: str,
    kind: str,
    error: str,
    *,
    hint: str | None = None,
    at: dict | None = None,
    nearest: list[dict] | None = None,
    target_id: str | None = None,
    question_fields: Sequence[str] | None = None,
    extra: dict | None = None,
) -> tuple[dict, dict]:
    content: dict[str, Any] = {"error": error}
    if hint:
        content["hint"] = hint
    if nearest is not None:
        content["nearest"] = nearest
    if extra:
        content.update(extra)
    # Refusal artifact has NO "error" key so current_artifacts retains nearest & reason
    artifact: dict[str, Any] = {
        "turn_id": turn_id,
        "domain": "proposal",
        "status": "refused",
        "kind": kind,
        "reason": error,
        "at": at,
        "target_id": target_id,
        "nearest": nearest or [],
    }
    if question_fields:
        artifact["question_fields"] = list(question_fields)
    return content, artifact


def _is_valid_start_iso(value: str | None) -> datetime | None:
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return to_local(dt) if dt.utcoffset() is not None else None


def _slot_keys_safe(dt: datetime | None) -> set[str]:
    if dt is None:
        return set()
    try:
        return set(booking_slot_keys(dt))
    except AppError:
        return set()


def _valid_entries(artifact: dict) -> list[dict]:
    return [
        entry
        for entry in artifact.get("results", [])
        if isinstance(entry, dict)
        and isinstance(entry.get("result"), dict)
        and not entry.get("error")
        and not entry.get("stale")
        and entry.get("status", "success") == "success"
        and not entry["result"].get("error")
    ]


def _time_grounded(recent: Sequence[dict], parsed_at: datetime) -> tuple[bool, str | None]:
    want_utc = _utc_iso(parsed_at)
    want_hm = (parsed_at.date().isoformat(), parsed_at.strftime("%H:%M"))
    valid_isos: set[str] = set()
    latest_status_by_hm: dict[tuple[str, str], str] = {}
    for art in recent:
        if art.get("domain") != "appointment":
            continue
        for entry in _valid_entries(art):
            if entry.get("source_tool") != "parse_time":
                continue
            res = entry["result"]
            st = res.get("status")
            if res.get("date") and res.get("time") and isinstance(st, str):
                latest_status_by_hm[(res["date"], res["time"])] = st
            if st == "valid" and res.get("iso"):
                valid_isos.add(_utc_iso(res["iso"]))
    if latest_status_by_hm.get(want_hm) == "needs_confirmation":
        return False, "Time was approximate (needs_confirmation); ask the customer to confirm an exact time before proposing."
    if want_utc not in valid_isos:
        return False, "Validate the exact slot with appointment_task before proposing."
    return True, None


def _target_grounded(
    recent: Sequence[dict],
    current_only: Sequence[dict],
    target_id: str,
    active_rev: dict | None,
) -> bool:
    if active_rev and active_rev.get("target_id") == target_id:
        return True
    turn_rt = [
        entry["result"]
        for art in current_only
        if art.get("domain") == "appointment"
        for entry in _valid_entries(art)
        if entry.get("source_tool") == "resolve_target"
    ]
    pool = turn_rt if turn_rt else [
        entry["result"]
        for art in recent
        if art.get("domain") == "appointment"
        for entry in _valid_entries(art)
        if entry.get("source_tool") == "resolve_target"
    ]
    grounded_targets = {
        (r["target"]["appointment_id"] if isinstance(r.get("target"), dict) else r.get("target"))
        for r in pool
        if r.get("target")
    }
    return target_id in grounded_targets


def _services_grounded(
    recent: Sequence[dict],
    sids: Sequence[str],
    target_appt,
    active_rev: dict | None,
) -> bool:
    grounded_sids: set[str] = set()
    if target_appt is not None:
        grounded_sids.update(canonical_service_id(s) for s in target_appt.service_ids)
    if active_rev is not None:
        grounded_sids.update(canonical_service_id(s) for s in (active_rev.get("service_ids") or []))
    for art in recent:
        for row in grounded_service_rows(art):
            grounded_sids.add(canonical_service_id(row["id"]))
    return all(canonical_service_id(sid) in grounded_sids for sid in sids)


def _is_swap_conflict(
    own_id: str,
    target_appt,
    turn_committed_items: Sequence[dict],
    current_only: Sequence[dict],
) -> bool:
    if target_appt is None:
        return False
    target_keys = _slot_keys_safe(quantize(target_appt.start_at))
    if not target_keys:
        return False
    for it in turn_committed_items:
        if it.get("kind") == "move" and it.get("target_id") == own_id and isinstance(it.get("held"), dict):
            dt = _is_valid_start_iso(it["held"].get("iso"))
            if dt is not None and (_slot_keys_safe(quantize(dt)) & target_keys):
                return True
    for art in current_only:
        if (
            art.get("domain") == "proposal"
            and art.get("status") == "refused"
            and art.get("kind") == "move"
            and art.get("target_id") == own_id
            and isinstance(art.get("at"), dict)
        ):
            dt = _is_valid_start_iso(art["at"].get("iso"))
            if dt is not None and (_slot_keys_safe(quantize(dt)) & target_keys):
                return True
    return False


def _spoken_when(intent: dict) -> str:
    return ((intent.get("held") or intent.get("previous_at") or intent.get("day") or {}).get("spoken")) or ""


async def _service_names(
    appts: AppointmentService,
    service_ids: list[str] | None,
    target_appt=None,
    *,
    target_id: str | None = None,
) -> list[str]:
    ids = [canonical_service_id(s) for s in service_ids] if service_ids else []
    if not ids:
        if target_appt is not None:
            ids = [canonical_service_id(s) for s in target_appt.service_ids]
        elif target_id:
            appt = await appts.repo.get_by_id(target_id)
            if appt is not None:
                ids = [canonical_service_id(s) for s in appt.service_ids]
    if not ids:
        return []
    found = await appts.catalog.repo.find_by_ids(ids)
    return [found[sid].name for sid in ids if sid in found]


async def _queue_summary(appts: AppointmentService, items: Sequence[dict]) -> list[dict]:
    out = []
    for q in items:
        when = (q.get("held") or q.get("previous_at") or {}).get("spoken")
        names = await _service_names(appts, q.get("service_ids"), target_id=q.get("target_id"))
        out.append({"kind": q.get("kind"), "when": when, "services": names})
    return out


def format_expired_drop_notice(items: Sequence[dict], *, address: str, catalog_names: dict[str, str]) -> str | None:
    """Format a Vietnamese notice listing expired or dropped requests for the customer."""
    if not items:
        return None
    parts = []
    for it in items:
        verb = _KIND_VI.get(it.get("kind", ""), "đặt lịch")
        svcs = ", ".join(
            catalog_names[canonical]
            for s in (it.get("service_ids") or [])
            if (canonical := canonical_service_id(s)) in catalog_names
        )
        raw_day = it.get("day")
        day_label = raw_day.get("spoken") if isinstance(raw_day, dict) else (it.get("day_spoken") or raw_day or "")
        when = (it.get("held") or it.get("previous_at") or {}).get("spoken") or day_label or ""
        desc = " ".join(p for p in [verb, svcs, when] if p)
        parts.append(desc)
    return f"Yêu cầu {'; '.join(parts)} em chưa làm, {address} cần thì nhắn lại ạ."


def evaluate_option_b_drop_notice(
    retime_revision: dict | None,
    messages: Sequence[BaseMessage],
    *,
    turn_id: str,
    address: str,
    catalog_names: dict[str, str],
) -> str | None:
    """Emit a drop-and-tell notice if this turn created a card without proposing the active re-time request."""
    if not retime_revision:
        return None
    prop_arts = [
        m.artifact
        for m in messages
        if isinstance(m, ToolMessage)
        and isinstance(m.artifact, dict)
        and m.artifact.get("turn_id") == turn_id
        and m.artifact.get("domain") == "proposal"
        and m.artifact.get("status") in {"proposed", "queued"}
    ]
    if not prop_arts:
        return None
    rev_kind = retime_revision["kind"]
    rev_target = retime_revision.get("target_id")
    matched = any(
        a.get("kind") == rev_kind and (rev_kind == "book" or a.get("target_id") == rev_target)
        for a in prop_arts
    )
    if matched:
        return None
    return format_expired_drop_notice([retime_revision], address=address, catalog_names=catalog_names)


def _proposed_response(
    *,
    turn_id: str,
    proposal: Proposal,
    svc_names: list[str],
    inherited_summary: list[dict],
) -> tuple[dict, dict]:
    local_start = to_local(proposal.start_at)
    spoken = format_vi_datetime(local_start)
    return {
        "status": "proposed",
        "proposal_id": str(proposal.id),
        "kind": proposal.kind,
        "when": spoken,
        "services": svc_names,
        "inherited_queue": inherited_summary,
    }, {
        "turn_id": turn_id,
        "domain": "proposal",
        "status": "proposed",
        "proposal_id": str(proposal.id),
        "kind": proposal.kind,
        "at": {"iso": local_start.isoformat(), "spoken": spoken},
        "service_ids": list(proposal.service_ids or []),
        "target_id": proposal.appointment_id,
    }


def _queued_response(
    *,
    turn_id: str,
    after_proposal_id: str,
    position: int,
    kind: str,
    at: dict | None,
    when: str,
    svc_names: list[str],
    service_ids: list[str],
    target_id: str | None,
    depends_on: str | None,
) -> tuple[dict, dict]:
    out_content: dict[str, Any] = {
        "status": "queued",
        "position": position,
        "after_proposal_id": after_proposal_id,
        "kind": kind,
        "when": when,
        "services": svc_names,
    }
    if depends_on:
        out_content["depends_on"] = depends_on
    return out_content, {
        "turn_id": turn_id,
        "domain": "proposal",
        "status": "queued",
        "after_proposal_id": after_proposal_id,
        "kind": kind,
        "at": at,
        "service_ids": service_ids,
        "target_id": target_id,
    }


class _Lifecycle:
    def __init__(self, *, db, user: User, thread_id: str, holder, asked_at: datetime):
        self.user = user
        self.thread_id = thread_id
        self.holder = holder
        self.asked_at = asked_at
        self.proposals = ProposalService(db)
        self.validator = ProposalValidator(db)
        self.ledger = TurnLedger(db)

    async def normalized(self, proposal_id: str) -> Proposal | None:
        proposal = await self.proposals.get(self.user, proposal_id, thread_id=self.thread_id)
        self.holder.mark_stale()
        return proposal

    async def outcome_patch(self, intent: dict | None, proposal: Proposal) -> dict:
        record = await self.ledger.decision_for_proposal(
            user_id=str(self.user.id), thread_id=self.thread_id,
            proposal_id=str(proposal.id), outcome=proposal.status,
        )
        outcome = record.decision if record else None
        if outcome is None:
            # Business expiry and legacy/direct decisions can have no chat ledger row.
            view = pending_view(proposal)
            status = proposal.status
            outcome = PendingOutcome(
                outcome="not_approvable" if status == "expired" else status,
                reason="expired" if status == "expired" else None, proposal_id=view.id, kind=view.kind,
                at=view.at, service_ids=view.service_ids, appointment_id=proposal.result_appointment_id,
                error=proposal.error,
            )
        return BookingIntentController.after_decision(
            intent, proposal, outcome, change=outcome.change,
            turn_id=record.turn_id if record else None, asked_at=record.asked_at if record else None,
        )

    async def advance(
        self,
        intent: dict | None,
        *,
        create: bool,
        projection: str | None = None,
        commit_turn_id: str | None = None,
        previous_digest: str | None = None,
        promoting: bool = False,
    ) -> dict:
        original = intent
        patch: dict[str, Any] = {}
        repo = self.proposals.repo
        live = await repo.outstanding(str(self.user.id), thread_id=self.thread_id)
        if live:
            live = await self.normalized(str(live.id))
            if live and live.status not in {"pending", "approving"}:
                live = None
        if intent is None:
            if not projection:
                return {}
            projected = await self.normalized(projection)
            if projected is None:
                return invariant_conflict(None)
            intent = _stored_request(projected)
            if intent is None:
                if live and live.id != projected.id:
                    return invariant_conflict(None)
                if projected.status in {"pending", "approving"}:
                    return {}
                return await self.outcome_patch(None, projected)

        promotion_failures: list[PromotionFailure] = []
        promotion_deadline: str | None = intent.get("expires_at") if promoting else None

        def _pop_next_head(current_intent: dict) -> dict | None:
            tail = list(current_intent.get("next_requests") or [])
            if not tail:
                return None
            nxt, *rest = tail
            deadline = promotion_deadline or (ensure_aware(self.asked_at) + timedelta(minutes=30)).isoformat()
            return {
                **nxt,
                "asks": BookingIntentController.missing(nxt),
                "next_requests": rest,
                "expires_at": deadline,
                "status": "collecting",
                "blocked_by_proposal_id": None,
            }

        while intent is not None:
            key = request_key(intent, self.user, self.thread_id)
            blocker = intent.get("blocked_by_proposal_id")
            if blocker:
                current = await self.normalized(blocker)
                if not current or not key or current.assembly_key != key:
                    return invariant_conflict(original)
            else:
                current = None
                if key:
                    current = await repo.by_assembly_key(str(self.user.id), key, thread_id=self.thread_id)
                if current:
                    current = await self.normalized(str(current.id))

            if current is None:
                if not promoting and live:
                    return invariant_conflict(original)
                if ensure_aware(self.asked_at) >= ensure_aware(datetime.fromisoformat(intent["expires_at"])):
                    out = {**patch, "booking_intent": None}
                    if promotion_failures:
                        out["promotion_failures"] = [pf.model_dump(mode="json") for pf in promotion_failures]
                    return out
                asks = BookingIntentController.missing(intent)
                if not promoting:
                    if asks or not create:
                        return {**patch, "booking_intent": {**intent, "asks": asks}}
                    checked = await self.validator.validate(self.user, intent, asked_at=self.asked_at)
                    if checked["status"] == "invalid":
                        return {
                            **patch,
                            "booking_intent": BookingIntentController.apply_invalidations(intent, checked),
                            "booking_commit_result": {"status": "committed", "validation": checked},
                        }
                else:
                    if asks:
                        promotion_failures.append(PromotionFailure(
                            kind=intent["kind"],
                            when=_spoken_when(intent),
                            reason=f"missing_{asks[0]}",
                            nearest=[],
                        ))
                        intent = _pop_next_head(intent)
                        continue
                    checked = await self.validator.validate(self.user, intent, asked_at=self.asked_at)
                    if checked["status"] == "invalid":
                        reason = checked.get("held_reason") or checked["invalid_fields"][0]
                        nearest = [Moment(**m) for m in (checked.get("nearest") or [])]
                        promotion_failures.append(PromotionFailure(
                            kind=intent["kind"],
                            when=_spoken_when(intent),
                            reason=reason,
                            nearest=nearest,
                        ))
                        intent = _pop_next_head(intent)
                        continue
                    if live:
                        return invariant_conflict(original)

                snapshot = _REQUEST.validate_python(intent, strict=True)
                recovery = {"request": snapshot, "commit_turn_id": commit_turn_id, "previous_digest": previous_digest}
                try:
                    current = await self.proposals.create_from_intent(
                        self.user, thread_id=self.thread_id, intent=intent, validated=checked, recovery=recovery
                    )
                except PendingProposalConflict:
                    self.holder.mark_stale()
                    return invariant_conflict(original)
                self.holder.mark_stale()

            if current.status == "approving":
                return invariant_conflict(original)
            if current.status == "pending":
                if live and live.id != current.id:
                    return invariant_conflict(original)
                if current.recovery:
                    intent = {**intent, "next_requests": current.recovery.request["next_requests"]}
                patch.update(BookingIntentController.acknowledge(intent, current))
                if "booking_control_result" in patch:
                    patch["booking_control_result"]["next_proposal_id"] = str(current.id)
                if promotion_failures:
                    patch["promotion_failures"] = [pf.model_dump(mode="json") for pf in promotion_failures]
                return patch

            if live and live.id == current.id:
                # The outstanding read preceded the terminal read of this same document.
                live = None
            outcome = await self.outcome_patch(intent, current)
            outcome_reason = (outcome.get("pending_outcome") or {}).get("reason")
            promote = (
                "pending_outcome" in outcome
                and bool(intent.get("next_requests"))
                and (
                    current.status in {"approved", "rejected"}
                    or (current.status == "failed" and outcome_reason != "slot_taken")
                )
            )
            if live and live.id != current.id and not promote:
                return invariant_conflict(original)
            patch.update(outcome)
            if not promote:
                if promotion_failures:
                    patch["promotion_failures"] = [pf.model_dump(mode="json") for pf in promotion_failures]
                return patch
            intent = patch["booking_intent"]
            promoting = True
            promotion_deadline = intent.get("expires_at") if intent else promotion_deadline
            create = True
            commit_turn_id = previous_digest = None

        if promoting:
            patch["booking_intent"] = None
        if promotion_failures:
            patch["promotion_failures"] = [pf.model_dump(mode="json") for pf in promotion_failures]
        return patch

    async def replay_turn(self, state: SalonState, turn_id: str) -> dict | None:
        """Repair a precise server operation when its graph node did not checkpoint."""
        if state.get("booking_committed_turn_id") == turn_id:
            return None
        original = state.get("booking_intent")
        intent = original
        user_id = str(self.user.id)
        record = await self.ledger.decision_for_turn(user_id=user_id, thread_id=self.thread_id, turn_id=turn_id)
        receipt = await self.proposals.repo.by_commit_turn(user_id, thread_id=self.thread_id, turn_id=turn_id)
        patch: dict[str, Any] = {}
        promoted = False
        recorded = (state.get("booking_control_result") or {}).get("decision")
        if record and recorded != record.decision.model_dump(mode="json"):
            decision = record.decision
            proposal = await self.normalized(decision.proposal_id)
            if proposal is None:
                return invariant_conflict(original)
            if intent and (request_key(intent, self.user, self.thread_id) != proposal.assembly_key
                           or intent.get("blocked_by_proposal_id") not in (None, str(proposal.id))):
                return invariant_conflict(original)
            if proposal.status == "expired" and decision.outcome in {"kept", "clarify"}:
                return await self.advance(intent, create=False, projection=str(proposal.id))
            # A consumed interrupt can leave no checkpoint pointer or parked request.
            # The ledger names the exact proposal and its insert carries the queue.
            source = intent or _stored_request(proposal)
            patch = BookingIntentController.after_decision(
                source, proposal, decision, change=decision.change, turn_id=record.turn_id, asked_at=record.asked_at,
            )
            if "pending_outcome" not in patch:
                return patch
            intent = patch["booking_intent"]
            promoted = bool(intent) and (
                decision.outcome in {"approved", "rejected"}
                or (decision.outcome == "failed" and decision.reason != "slot_taken")
            )
            if decision.outcome in {"kept", "clarify"}:
                if source:
                    intent = BookingIntentController.acknowledge(source, proposal)["booking_intent"]
                    patch["booking_intent"] = intent

        if receipt:
            receipt = await self.normalized(str(receipt.id))
            if receipt and receipt.recovery:
                if receipt.recovery.previous_digest != _digest(intent) and (
                    not intent or request_key(intent, self.user, self.thread_id) != receipt.assembly_key
                    or intent.get("blocked_by_proposal_id") not in (None, str(receipt.id))
                ):
                    return invariant_conflict(original)
                result = await self.advance(_stored_request(receipt), create=False)
                if result.get("booking_commit_result", {}).get("status") == "rejected":
                    return invariant_conflict(original)
                return {**patch, **result, "booking_committed_turn_id": turn_id}

        if not patch:
            return None
        if not promoted:
            live = await self.proposals.repo.outstanding(user_id, thread_id=self.thread_id)
            if live and str(live.id) != record.decision.proposal_id:
                live = await self.normalized(str(live.id))
                if live and live.status in {"pending", "approving"}:
                    return invariant_conflict(original)
        else:
            result = await self.advance(intent, create=True, promoting=True)
            if result.get("booking_commit_result", {}).get("status") == "rejected":
                return invariant_conflict(original)
            patch.update(result)
            next_id = result.get("booking_commit_result", {}).get("proposal_id")
            if next_id:
                patch["booking_control_result"]["next_proposal_id"] = next_id
            if result.get("promotion_failures") and record and not record.decision.promotion_failures:
                failures = [PromotionFailure.model_validate(pf) for pf in result["promotion_failures"]]
                updated = record.decision.model_copy(update={"promotion_failures": failures})
                await self.ledger.set_decision(turn_id, updated)
                dumped = updated.model_dump(mode="json")
                patch["pending_outcome"] = dumped
                if "booking_control_result" in patch:
                    patch["booking_control_result"]["decision"] = dumped
        return patch

    async def submit_proposal(
        self,
        *,
        turn_id: str,
        messages: Sequence[BaseMessage],
        retime_revision: dict | None,
        previous_digest: str | None = None,
        kind: Literal["book", "move", "cancel"],
        start_at: str | None = None,
        service_ids: list[str] | None = None,
        target_id: str | None = None,
        lock: asyncio.Lock | None = None,
    ) -> tuple[dict, dict]:
        """Direct truth-checked proposal assembly tool backend (Spec v1.14 §3.2)."""
        active_rev = (
            retime_revision
            if retime_revision
            and ensure_aware(self.asked_at) < ensure_aware(datetime.fromisoformat(retime_revision["expires_at"]))
            else None
        )
        appts = AppointmentService(self.proposals.repo.collection.database)
        sids = [canonical_service_id(s) for s in (service_ids or [])] if kind != "cancel" else []

        # Pure synchronous checks before acquiring lock (0 awaits before lock so parallel calls cannot overtake)
        parsed_at: datetime | None = None
        moment: dict | None = None
        if kind in {"book", "move"}:
            parsed_at = _is_valid_start_iso(start_at)
            if parsed_at is None:
                return _refusal(
                    turn_id, kind, "unverified_time", target_id=target_id,
                    hint="start_at must be an exact ISO 8601 datetime with timezone offset copied from parse_time.iso or hold_slot.held.iso (never spoken Vietnamese).",
                )
            moment = {"iso": parsed_at.isoformat(), "spoken": format_vi_datetime(parsed_at)}

        recent = _recent_turn_artifacts(messages, turn_id, turns=3)
        current_only = [a for a in recent if a.get("turn_id") == turn_id]

        # Check 2: parse_time(status="valid") grounding — NO purpose condition and zero NLP clock scan
        if kind in {"book", "move"} and parsed_at is not None:
            ok_time, time_hint = _time_grounded(recent, parsed_at)
            if not ok_time:
                return _refusal(turn_id, kind, "unverified_time", hint=time_hint, at=moment, target_id=target_id)

        utc_part = _utc_iso(parsed_at) if parsed_at else ""
        intent_id = hashlib.sha256(
            f"{turn_id}|{kind}|{target_id or ''}|{utc_part}|{','.join(sorted(sids))}".encode()
        ).hexdigest()[:24]

        async def _critical() -> tuple[dict, dict]:
            # Check 1 (Spec §3.2.1): no non-expired pending/approving proposal from an earlier turn
            live_any = await self.proposals.repo.outstanding(str(self.user.id), thread_id=self.thread_id)
            if live_any is not None:
                live_any = await self.normalized(str(live_any.id))
            if (
                live_any is not None
                and live_any.status in {"pending", "approving"}
                and (not live_any.recovery or live_any.recovery.commit_turn_id != turn_id)
            ):
                logger.warning("pending_proposal_exists_invariant", extra={"turn_id": turn_id, "proposal_id": str(live_any.id)})
                return _refusal(turn_id, kind, "pending_proposal_exists", at=moment, target_id=target_id)

            # Check 0: by_commit_turn replay/closed check BEFORE mutable DB checks (Check 3 & 4)
            existing = await self.proposals.repo.by_commit_turn(str(self.user.id), thread_id=self.thread_id, turn_id=turn_id)
            existing_queue: list[dict] = []
            if existing is not None:
                existing = await self.normalized(str(existing.id))
                if existing is None:
                    return _refusal(
                        turn_id, kind, "proposal_closed", at=moment, target_id=target_id,
                        extra={"status": "missing"},
                    )
                existing_queue = (existing.recovery.request.get("next_requests") if existing.recovery else []) or []
                if existing.intent_id == intent_id:
                    if existing.status != "pending":
                        return _refusal(
                            turn_id, kind, "proposal_closed", at=moment, target_id=target_id,
                            extra={"status": existing.status},
                        )
                    svc_names = await _service_names(appts, existing.service_ids, target_id=existing.appointment_id)
                    inherited = await _queue_summary(appts, existing_queue)
                    return _proposed_response(
                        turn_id=turn_id, proposal=existing, svc_names=svc_names, inherited_summary=inherited,
                    )
                if existing.status != "pending":
                    return _refusal(
                        turn_id, kind, "proposal_closed", at=moment, target_id=target_id,
                        extra={"status": existing.status},
                    )
                for idx, q in enumerate(existing_queue):
                    if q.get("intent_id") == intent_id:
                        svc_names = await _service_names(appts, q.get("service_ids"), target_id=q.get("target_id"))
                        at_dict = q.get("held") or q.get("previous_at")
                        return _queued_response(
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

            # Check 3: target grounding (DB ownership + resolve_target override rule + retime_revision immunity)
            target_appt = None
            prev_moment: dict | None = None
            if kind in {"move", "cancel"}:
                if not target_id:
                    return _refusal(
                        turn_id, kind, "unverified_target", at=moment, target_id=target_id,
                        hint="Resolve the exact appointment with appointment_task before proposing.",
                    )
                target_appt = await appts.repo.get_by_id(target_id)
                if (
                    target_appt is None
                    or target_appt.user_id != str(self.user.id)
                    or target_appt.status != "booked"
                    or ensure_aware(target_appt.start_at) <= ensure_aware(self.asked_at)
                ):
                    return _refusal(
                        turn_id, kind, "unverified_target", at=moment, target_id=target_id,
                        hint="Target appointment is not an upcoming booked appointment.",
                    )
                if not _target_grounded(recent, current_only, target_id, active_rev):
                    return _refusal(
                        turn_id, kind, "unverified_target", at=moment, target_id=target_id,
                        hint="Resolve the exact appointment with appointment_task before proposing.",
                    )
                prev_local = to_local(target_appt.start_at)
                prev_moment = {"iso": prev_local.isoformat(), "spoken": format_vi_datetime(prev_local)}
                if kind == "move" and parsed_at is not None and _utc_iso(parsed_at) == _utc_iso(prev_local):
                    return _refusal(
                        turn_id, kind, "same_time", at=moment, target_id=target_id,
                        hint="New time is identical to the existing appointment's time.",
                    )

            # Check 4: service grounding (active DB check + v1.11 1-hit search_services uniqueness rule)
            if sids:
                catalog_map = await appts.catalog.repo.find_by_ids(sids)
                if any(sid not in catalog_map or not catalog_map[sid].active for sid in sids):
                    return _refusal(
                        turn_id, kind, "unknown_service", at=moment, target_id=target_id,
                        hint="One or more service_ids are invalid or inactive.",
                    )
                if not _services_grounded(recent, sids, target_appt, active_rev):
                    return _refusal(
                        turn_id, kind, "unverified_service", at=moment, target_id=target_id,
                        hint="Look up services with service_task before proposing.",
                    )
            elif kind in {"book", "move"}:
                # Check 4b: block empty service_ids when a matching-purpose lookup remained unclear or failed
                want_purpose = "book" if kind == "book" else "change_service"
                for art in current_only:
                    if art.get("domain") != "service":
                        continue
                    art_purpose = art.get("purpose")
                    is_need_info_service = (
                        art.get("subagent_status") == "need_info"
                        and "service" in (art.get("question_fields") or [])
                    )
                    if (
                        art_purpose == want_purpose
                        and (is_need_info_service or not grounded_service_rows(art))
                    ) or (art_purpose is None and is_need_info_service):
                        return _refusal(
                            turn_id,
                            kind,
                            "service_needs_clarification",
                            at=moment,
                            target_id=target_id,
                            question_fields=["service"],
                            hint=(
                                "The customer named a service that has not been uniquely identified yet. "
                                "Ask the customer which specific service they want before calling "
                                "propose_book or propose_move."
                            ),
                        )
                if any(
                    isinstance(msg, ToolMessage)
                    and msg.name == "service_task"
                    and isinstance(msg.artifact, dict)
                    and msg.artifact.get("turn_id") == turn_id
                    and msg.artifact.get("domain") == "service"
                    and msg.artifact.get("purpose") == want_purpose
                    and not msg.artifact.get("stale")
                    and (msg.status == "error" or bool(msg.artifact.get("error")))
                    for msg in messages
                ):
                    return _refusal(
                        turn_id,
                        kind,
                        "service_lookup_failed",
                        at=moment,
                        target_id=target_id,
                        hint=(
                            "The service lookup failed this turn; do not create a booking or move "
                            "without the customer's service. Retry service_task or ask the customer "
                            "to clarify."
                        ),
                    )

            candidate: dict[str, Any] = {
                "intent_id": intent_id,
                "kind": kind,
                "service_ids": sids,
                "service_wanted": bool(sids),
                "day": _day_moment(parsed_at.date().isoformat()) if parsed_at else None,
                "held": moment,
                "target_id": target_id,
                "previous_at": prev_moment,
                "asks": [],
                "opened_turn_id": turn_id,
                "progress_turn_id": turn_id,
                "expires_at": (ensure_aware(self.asked_at) + timedelta(minutes=30)).isoformat(),
            }

            # Check 0a: Replay check via assembly_key (Card #1 idempotency)
            key = assembly_key(
                str(self.user.id), self.thread_id, intent_id, kind,
                parsed_at if kind != "cancel" else None,
                None if (kind == "move" and not sids) else sids,
                target_id,
                to_local(target_appt.start_at) if target_appt else None,
            )
            replay = await self.proposals.repo.by_assembly_key(str(self.user.id), key, thread_id=self.thread_id)
            if replay is not None:
                fresh = await self.normalized(str(replay.id))
                if fresh is not None and fresh.status == "pending":
                    svc_names = await _service_names(appts, fresh.service_ids, target_appt)
                    inherited = await _queue_summary(
                        appts, (fresh.recovery.request.get("next_requests") if fresh.recovery else [])
                    )
                    return _proposed_response(
                        turn_id=turn_id, proposal=fresh, svc_names=svc_names, inherited_summary=inherited,
                    )
                return _refusal(
                    turn_id, kind, "proposal_closed", at=moment, target_id=target_id,
                    extra={"status": fresh.status if fresh else "missing"},
                )

            # Collision items include active_rev's queue; freed_targets only includes committed this-turn Card #1 + its queue
            collision_items: list[dict] = []
            turn_committed_items: list[dict] = []
            if existing is not None and existing.recovery is not None:
                turn_committed_items.append(existing.recovery.request)
                turn_committed_items.extend(existing_queue)
                collision_items.extend(turn_committed_items)
            elif active_rev is not None:
                collision_items.extend(active_rev.get("next_requests") or [])

            # Check 5: duplicate_target & 60-min frame overlap duplicate_slot
            if target_id and any(it.get("target_id") == target_id for it in collision_items):
                return _refusal(turn_id, kind, "duplicate_target", at=moment, target_id=target_id)
            if parsed_at is not None:
                new_keys = _slot_keys_safe(parsed_at)
                if new_keys:
                    for it in collision_items:
                        if it.get("kind") in {"book", "move"} and isinstance(it.get("held"), dict) and it["held"].get("iso"):
                            old_keys = _slot_keys_safe(_is_valid_start_iso(it["held"]["iso"]))
                            if new_keys & old_keys:
                                return _refusal(turn_id, kind, "duplicate_slot", at=moment, target_id=target_id)

            # Check 6: live ProposalValidator + swap_not_supported BEFORE freed_targets dependent queuing
            freed_targets = [
                it["target_id"] for it in turn_committed_items
                if it.get("kind") in {"cancel", "move"} and it.get("target_id")
            ]
            checked = await self.validator.validate(self.user, candidate, asked_at=self.asked_at)
            depends_on: str | None = None
            if checked["status"] == "invalid":
                if checked["invalid_fields"] == ["held"] and checked.get("held_reason") == "slot_taken" and parsed_at is not None:
                    own = await appts.own_covering(self.user, parsed_at, ignore_appointment_id=target_id)
                    if kind == "move" and own is not None and _is_swap_conflict(
                        str(own.id), target_appt, turn_committed_items, current_only
                    ):
                        return _refusal(turn_id, kind, "swap_not_supported", at=moment, target_id=target_id)
                    if existing is not None and freed_targets:
                        rechecked = await self.validator.validate(
                            self.user, candidate, asked_at=self.asked_at, ignore_appointment_ids=freed_targets,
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
                            self.user, parsed_at, ignore_appointment_id=target_id, ignore_appointment_ids=freed_targets,
                        )
                    if checked["status"] == "invalid" and own is not None and str(own.id) not in freed_targets:
                        return _refusal(
                            turn_id, kind, "blocked_by_own_appointment",
                            hint="Propose the cancel or move of that appointment first, then call this again.",
                            at=moment, nearest=checked.get("nearest"), target_id=target_id,
                            extra={"appointment_id": str(own.id)},
                        )
                if checked["status"] == "invalid":
                    err = checked.get("held_reason") or checked["invalid_fields"][0]
                    return _refusal(
                        turn_id, kind, err, at=moment, nearest=checked.get("nearest"),
                        target_id=target_id, extra={"details": checked},
                    )

            svc_names = await _service_names(appts, checked["service_ids"], target_appt)
            spoken = format_vi_datetime(to_local(datetime.fromisoformat(checked["start_at"])))

            # Check 7: Proposal #1 vs Queued #2+ (both via self.proposals* for Write Fence)
            if existing is None:
                inherited = list(active_rev["next_requests"]) if active_rev else []
                recovery = {
                    "request": {**candidate, "next_requests": inherited},
                    "commit_turn_id": turn_id,
                    "previous_digest": previous_digest if previous_digest is not None else _digest(None),
                    "dropped_reported": False,
                }
                try:
                    proposal = await self.proposals.create_from_intent(
                        self.user, thread_id=self.thread_id, intent=candidate, validated=checked, recovery=recovery,
                    )
                except PendingProposalConflict:
                    self.holder.mark_stale()
                    return _refusal(turn_id, kind, "pending_proposal_exists", at=moment, target_id=target_id)
                self.holder.mark_stale()
                if proposal.status != "pending":
                    return _refusal(
                        turn_id, kind, "proposal_closed", at=moment, target_id=target_id,
                        extra={"status": proposal.status},
                    )
                inherited_summary = await _queue_summary(
                    appts, (proposal.recovery.request.get("next_requests") if proposal.recovery else [])
                )
                return _proposed_response(
                    turn_id=turn_id, proposal=proposal, svc_names=svc_names, inherited_summary=inherited_summary,
                )

            queued_item = {**candidate, "depends_on": depends_on} if depends_on else candidate
            updated = await self.proposals.repo.append_next_request(
                str(self.user.id), str(existing.id), queued_item, thread_id=self.thread_id, commit_turn_id=turn_id,
            )
            self.holder.mark_stale()
            if updated is None:
                # Re-read to distinguish idempotent duplicate from concurrent close/expiry (Spec §3.2.0)
                fresh = await self.normalized(str(existing.id))
                q_now = (fresh.recovery.request.get("next_requests") if (fresh and fresh.recovery) else []) or []
                if fresh is None or fresh.status != "pending" or not any(q.get("intent_id") == intent_id for q in q_now):
                    return _refusal(
                        turn_id, kind, "proposal_closed", at=moment, target_id=target_id,
                        extra={"status": fresh.status if fresh else "missing"},
                    )
                updated = fresh
            q_list = (updated.recovery.request.get("next_requests") if updated.recovery else []) or []
            pos = next((i + 2 for i, q in enumerate(q_list) if q.get("intent_id") == intent_id), len(q_list) + 1)
            return _queued_response(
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


async def submit_proposal(
    *,
    db,
    user: User,
    thread_id: str,
    turn_id: str,
    asked_at: datetime,
    holder,
    messages: Sequence[BaseMessage],
    retime_revision: dict | None,
    previous_digest: str | None = None,
    kind: Literal["book", "move", "cancel"],
    start_at: str | None = None,
    service_ids: list[str] | None = None,
    target_id: str | None = None,
    lock: asyncio.Lock | None = None,
) -> tuple[dict, dict]:
    """Validate and persist a direct propose_* tool call under an optional per-turn lock."""
    lifecycle = _Lifecycle(db=db, user=user, thread_id=thread_id, holder=holder, asked_at=asked_at)
    return await lifecycle.submit_proposal(
        turn_id=turn_id,
        messages=messages,
        retime_revision=retime_revision,
        previous_digest=previous_digest,
        kind=kind,
        start_at=start_at,
        service_ids=service_ids,
        target_id=target_id,
        lock=lock,
    )


async def prepare_proposal(intent: dict, *, user: User, thread_id: str, db, holder, asked_at: datetime,
                           previous_intent: dict | None = None) -> dict:
    """Validate and persist a complete committed request, or acknowledge its exact prior assembly."""
    lifecycle = _Lifecycle(db=db, user=user, thread_id=thread_id, holder=holder, asked_at=asked_at)
    return await lifecycle.advance(intent, create=True, commit_turn_id=intent["progress_turn_id"],
                                   previous_digest=_digest(previous_intent))


async def reconcile(state: SalonState, *, db, user: User, thread_id: str, holder, asked_at: datetime,
                    recovery_turn_id: str | None = None) -> dict:
    """Replay durable work and finish any successor whose predecessor was decided."""
    lifecycle = _Lifecycle(db=db, user=user, thread_id=thread_id, holder=holder, asked_at=asked_at)
    if recovery_turn_id:
        replayed = await lifecycle.replay_turn(state, recovery_turn_id)
        if replayed is not None:
            return replayed
    projection = (state.get("proposal_interrupt_payload") or {}).get("proposal_id")
    if not projection:
        created = (state.get("booking_commit_result") or {}).get("proposal_id")
        decision = (state.get("booking_control_result") or {}).get("decision") or {}
        if decision.get("outcome") in {"kept", "clarify"} or created != decision.get("proposal_id"):
            projection = created
    return await lifecycle.advance(state.get("booking_intent"), create=False, projection=projection)
