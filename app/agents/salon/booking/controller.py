"""Booking state helpers: expiry, missing fields, acknowledgement, decision advancement, and re-time revision."""

from copy import deepcopy
from datetime import date, datetime, timedelta

from app.agents.salon.shared.schemas import PendingOutcome
from app.core.clock import TZ, ensure_aware, to_local
from app.core.vi_format import format_vi_datetime
from app.models.proposal import Proposal

_TTL = timedelta(minutes=30)


def _day_moment(day_str: str) -> dict:
    parsed = date.fromisoformat(day_str)
    noon = datetime(parsed.year, parsed.month, parsed.day, 12, 0, tzinfo=TZ)
    return {
        "iso": day_str,
        "spoken": format_vi_datetime(noon).split(", ", 1)[0],
    }


def missing(intent: dict) -> list[str]:
    """Derive the fields a booking request still needs."""
    kind = intent["kind"]
    asks = []
    if kind in ("move", "cancel") and not (intent.get("target_id") and intent.get("previous_at")):
        asks.append("which_appointment")
    needs_services = (
        (kind == "book" and intent["service_wanted"])
        or (kind == "move" and "service" in intent.get("asks", []))
    )
    if needs_services and not intent["service_ids"]:
        asks.append("service")
    if kind in ("book", "move") and not intent.get("held"):
        asks.append("time" if intent.get("day") else "day")
    return asks


def start_turn(intent: dict | None, asked_at: datetime) -> dict | None:
    """Expire the active intent or refresh its activity deadline."""
    asked_at = ensure_aware(asked_at)
    if intent is None or asked_at >= ensure_aware(datetime.fromisoformat(intent["expires_at"])):
        return None
    return {**deepcopy(intent), "expires_at": (asked_at + _TTL).isoformat()}


def _patch(intent: dict | None, status: str, **result) -> dict:
    return {"booking_intent": intent, "booking_commit_result": {"status": status, **result}}


def build_retime_revision(
    proposal: Proposal,
    queue: list[dict],
    *,
    expires_at: datetime,
) -> dict:
    """Build a standalone re-time revision context carrying any queued requests."""
    local = to_local(proposal.start_at)
    day_iso = local.date().isoformat()
    prev = (
        {
            "iso": to_local(proposal.target_snapshot.start_at).isoformat(),
            "spoken": format_vi_datetime(proposal.target_snapshot.start_at),
        }
        if proposal.target_snapshot is not None
        else None
    )
    return {
        "kind": proposal.kind,
        "day": day_iso,
        "day_spoken": _day_moment(day_iso)["spoken"],
        "service_ids": list(proposal.service_ids or []),
        "target_id": proposal.appointment_id,
        "previous_at": prev,
        "next_requests": deepcopy(queue),
        "source_proposal_id": str(proposal.id),
        "expires_at": ensure_aware(expires_at).isoformat(),
    }


class BookingIntentController:
    """Apply durable booking lifecycle transitions and proposal decisions."""

    missing = staticmethod(missing)
    start_turn = staticmethod(start_turn)

    @staticmethod
    def apply_invalidations(intent: dict, validation: dict) -> dict:
        updated = deepcopy(intent)
        fields = validation["invalid_fields"]
        if "target_id" in fields:
            updated.update(target_id=None, previous_at=None)
        if "held" in fields:
            updated["held"] = None
        if "service_ids" in fields:
            updated["service_ids"] = list(validation["retained_service_ids"])
            if updated["kind"] == "move" and not updated["service_ids"]:
                updated["asks"] = ["service"]
        updated["asks"] = missing(updated)
        return updated

    @staticmethod
    def acknowledge(intent: dict, proposal: Proposal) -> dict:
        parked = None
        if intent["next_requests"]:
            parked = {**intent, "status": "proposal_pending", "blocked_by_proposal_id": str(proposal.id)}
        return _patch(parked, "committed", proposal_id=str(proposal.id))

    @staticmethod
    def after_decision(
        intent: dict | None,
        proposal: Proposal,
        outcome: PendingOutcome,
        *,
        change: str | None,
        turn_id: str | None = None,
        asked_at: datetime | None = None,
    ) -> dict:
        """Apply a scoped durable decision to the request that produced its proposal."""
        raw = outcome.model_dump(mode="json")
        patch: dict = {
            "booking_intent": intent,
            "pending_outcome": raw,
            "booking_control_result": {"status": outcome.outcome, "decision": raw},
        }
        status = proposal.status
        if outcome.proposal_id != str(proposal.id):
            raise ValueError("Decision refers to a different proposal")
        if outcome.outcome in {"kept", "clarify"} and status == "pending":
            return patch
        expired = status == "expired" and outcome.reason == "expired"
        if status != outcome.outcome and not expired:
            return {"booking_intent": intent, "booking_control_result": {"status": "stale"}}

        queue = (
            deepcopy(intent["next_requests"])
            if intent is not None
            else (
                deepcopy(proposal.recovery.request.get("next_requests") or [])
                if proposal.recovery is not None
                else []
            )
        )
        patch["proposal_interrupt_payload"] = None
        patch["booking_intent"] = None
        patch["retime_revision"] = None
        deadline = ensure_aware(asked_at or proposal.updated_at) + _TTL
        promote_status = status in {"approved", "rejected"} or (
            status == "failed" and outcome.reason != "slot_taken"
        )
        if promote_status and queue:
            head, *tail = queue
            patch["booking_intent"] = {
                **head,
                "asks": missing(head),
                "next_requests": tail,
                "expires_at": deadline.isoformat(),
                "status": "collecting",
                "blocked_by_proposal_id": None,
            }
            return patch

        changing = status == "superseded"
        retry_slot = status == "failed" and outcome.reason == "slot_taken"
        if not (changing or retry_slot) or proposal.kind == "cancel":
            return patch
        patch["retime_revision"] = build_retime_revision(proposal, queue, expires_at=deadline)
        return patch
