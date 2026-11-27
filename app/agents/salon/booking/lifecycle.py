"""Reconcile checkpoint requests with scoped Mongo proposals without repeating decisions."""
import hashlib
import json
from datetime import datetime

from pydantic import TypeAdapter

from app.agents.salon.booking.contracts import QueuedBookingRequest
from app.agents.salon.booking.controller import BookingIntentController
from app.agents.salon.orchestrator.state import SalonState
from app.agents.salon.shared.context import pending_view
from app.agents.salon.shared.schemas import PendingOutcome
from app.agents.salon.turn.ledger import TurnLedger
from app.models.proposal import Proposal
from app.models.user import User
from app.services.proposal import PendingProposalConflict, ProposalService, assembly_key
from app.services.proposal_validator import ProposalValidator


class _ResolvedRequest(QueuedBookingRequest):
    next_requests: list[QueuedBookingRequest]


_REQUEST = TypeAdapter(_ResolvedRequest)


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

    async def advance(self, intent: dict | None, *, create: bool, projection: str | None = None,
                      commit_turn_id: str | None = None, previous_digest: str | None = None) -> dict:
        original = intent
        patch = {}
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
                if live:
                    return invariant_conflict(original)
                if self.asked_at >= datetime.fromisoformat(intent["expires_at"]):
                    return {**patch, "booking_intent": None}
                asks = BookingIntentController.missing(intent)
                if asks or not create:
                    return {**patch, "booking_intent": {**intent, "asks": asks}}
                checked = await self.validator.validate(self.user, intent, asked_at=self.asked_at)
                if checked["status"] == "invalid":
                    return {**patch, "booking_intent": BookingIntentController.apply_invalidations(intent, checked),
                            "booking_commit_result": {"status": "committed", "validation": checked}}
                snapshot = _REQUEST.validate_python(intent, strict=True)
                recovery = {"request": snapshot, "commit_turn_id": commit_turn_id, "previous_digest": previous_digest}
                try:
                    current = await self.proposals.create_from_intent(
                        self.user, thread_id=self.thread_id, intent=intent, validated=checked, recovery=recovery)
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
                return patch

            if live and live.id == current.id:
                # The outstanding read preceded the terminal read of this same document.
                live = None
            promote = current.status in {"approved", "rejected"} and bool(intent["next_requests"])
            if live and live.id != current.id and not promote:
                return invariant_conflict(original)
            patch.update(await self.outcome_patch(intent, current))
            if not promote:
                return patch
            intent = patch["booking_intent"]
            create = True
            commit_turn_id = previous_digest = None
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
        patch = {}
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
            promoted = bool(intent) and decision.outcome in {"approved", "rejected"}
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
            result = await self.advance(intent, create=True)
            if result.get("booking_commit_result", {}).get("status") == "rejected":
                return invariant_conflict(original)
            patch.update(result)
            next_id = result.get("booking_commit_result", {}).get("proposal_id")
            if next_id:
                patch["booking_control_result"]["next_proposal_id"] = next_id
        return patch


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
