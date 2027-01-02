"""MongoDB-backed queue promotion, re-time revision construction, and drop notices."""
from __future__ import annotations

from collections.abc import Sequence
from copy import deepcopy
from datetime import date, datetime, timedelta

from langchain_core.messages import BaseMessage, ToolMessage
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.salon.booking.contracts import PromotionResult
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.shared.ledger import TurnLedger
from app.agents.salon.shared.schemas import Moment, PendingOutcome, PromotionFailure
from app.core.clock import TZ, ensure_aware, to_local
from app.core.vi_format import format_vi_datetime
from app.models.proposal import Proposal, RetimeMoment, RetimeRevisionDoc
from app.models.service import canonical_service_id
from app.models.user import User
from app.services.proposal import PendingProposalConflict, ProposalService, assembly_key
from app.services.proposal_validator import ProposalValidator

RETIME_TTL = timedelta(minutes=30)

_KIND_VI = {"book": "đặt lịch", "move": "đổi lịch", "cancel": "hủy lịch"}
_TERMINAL_OR_ACTIVE = frozenset({"approving", "approved", "rejected", "superseded", "expired", "failed"})


def day_moment(day_str: str) -> dict:
    parsed = date.fromisoformat(day_str)
    noon = datetime(parsed.year, parsed.month, parsed.day, 12, 0, tzinfo=TZ)
    return {
        "iso": day_str,
        "spoken": format_vi_datetime(noon).split(", ", 1)[0],
    }


def spoken_when(request: dict) -> str:
    return ((request.get("held") or request.get("previous_at") or request.get("day") or {}).get("spoken")) or ""


def missing_fields(request: dict) -> list[str]:
    """Derive the fields a queued booking request still needs."""
    kind = request["kind"]
    asks: list[str] = []
    if kind in ("move", "cancel") and not (request.get("target_id") and request.get("previous_at")):
        asks.append("which_appointment")
    needs_services = (
        (kind == "book" and request["service_wanted"])
        or (kind == "move" and "service" in request.get("asks", []))
    )
    if needs_services and not request["service_ids"]:
        asks.append("service")
    if kind in ("book", "move") and not request.get("held"):
        asks.append("time" if request.get("day") else "day")
    return asks


def request_key(request: dict, user: User, thread_id: str) -> str | None:
    if missing_fields(request):
        return None
    return assembly_key(
        str(user.id),
        thread_id,
        request["intent_id"],
        request["kind"],
        datetime.fromisoformat(request["held"]["iso"]) if request["held"] else None,
        request["service_ids"],
        request["target_id"],
        datetime.fromisoformat(request["previous_at"]["iso"]) if request["previous_at"] else None,
    )


def build_retime_revision(
    proposal: Proposal,
    queue: Sequence[dict],
    *,
    expires_at: datetime,
) -> RetimeRevisionDoc:
    """Build an atomic MongoDB re-time revision document carrying any queued follow-ups."""
    if proposal.kind == "cancel":
        raise ValueError("Cancel proposals cannot create a re-time revision")
    local = to_local(proposal.start_at)
    day_iso = local.date().isoformat()
    prev = (
        RetimeMoment(
            iso=to_local(proposal.target_snapshot.start_at).isoformat(),
            spoken=format_vi_datetime(proposal.target_snapshot.start_at),
        )
        if proposal.target_snapshot is not None
        else None
    )
    return RetimeRevisionDoc(
        kind=proposal.kind,
        day=day_iso,
        day_spoken=day_moment(day_iso)["spoken"],
        service_ids=list(proposal.service_ids or []),
        target_id=proposal.appointment_id,
        previous_at=prev,
        next_requests=deepcopy(list(queue)),
        source_proposal_id=str(proposal.id),
        expires_at=ensure_aware(expires_at),
    )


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


def _qualifies_for_promotion(outcome: PendingOutcome) -> bool:
    return outcome.outcome in {"approved", "rejected"} or (
        outcome.outcome == "failed" and outcome.reason != "slot_taken"
    )


def _invalid_reason(checked: dict) -> str:
    """A stopped service comes first: another time would only be refused again."""
    if "service_ids" in checked["invalid_fields"]:
        return "service_ids"
    return checked.get("held_reason") or checked["invalid_fields"][0]


async def _validate_skipped_prefix(
    validator: ProposalValidator,
    user: User,
    prefix: Sequence[dict],
    *,
    asked_at: datetime,
    fresh_deadline: str,
) -> list[PromotionFailure]:
    """Read-only re-validation of skipped queue items during crash replay."""
    recovered: list[PromotionFailure] = []
    for raw_item in prefix:
        item = {**deepcopy(raw_item), "expires_at": fresh_deadline}
        asks = missing_fields(item)
        if asks:
            recovered.append(
                PromotionFailure(
                    kind=item["kind"],
                    when=spoken_when(item),
                    reason=f"missing_{asks[0]}",
                    nearest=[],
                )
            )
            continue
        checked = await validator.validate(user, item, asked_at=asked_at)
        if checked["status"] == "invalid":
            reason = _invalid_reason(checked)
            nearest = [Moment(**m) for m in (checked.get("nearest") or [])]
            recovered.append(
                PromotionFailure(
                    kind=item["kind"],
                    when=spoken_when(item),
                    reason=reason,
                    nearest=nearest,
                )
            )
    return recovered


async def promote_next_requests(
    db: AsyncIOMotorDatabase,
    user: User,
    *,
    thread_id: str,
    proposal: Proposal,
    outcome: PendingOutcome,
    asked_at: datetime,
    holder: SnapshotHolder,
    ledger: TurnLedger,
    turn_id: str,
) -> PromotionResult:
    """Idempotently promote the next valid queued request from MongoDB after a card decision."""
    if proposal.recovery is None or not _qualifies_for_promotion(outcome):
        return PromotionResult(next_proposal=None, failures=[], outcome=outcome)

    queue = list(proposal.recovery.request.get("next_requests") or [])
    if not queue:
        return PromotionResult(next_proposal=None, failures=[], outcome=outcome)

    proposals = ProposalService(db)
    validator = ProposalValidator(db)
    fresh_deadline = (ensure_aware(asked_at) + RETIME_TTL).isoformat()
    next_proposal: Proposal | None = None
    failures: list[PromotionFailure] = []

    # Pass 1: read-only idempotency scan across queued items (handles crash replay safely).
    for idx, raw_item in enumerate(queue):
        key = request_key(raw_item, user, thread_id)
        if key is None:
            continue
        existing = await proposals.find_by_assembly_key(user, key, thread_id=thread_id)
        if existing is None:
            continue
        normalized = await proposals.get(user, str(existing.id), thread_id=thread_id)
        if normalized is None:
            continue
        if normalized.status == "pending":
            next_proposal = normalized
            if not outcome.promotion_failures and idx > 0:
                failures = await _validate_skipped_prefix(
                    validator, user, queue[:idx], asked_at=asked_at, fresh_deadline=fresh_deadline,
                )
            break
        if normalized.status in _TERMINAL_OR_ACTIVE:
            # A later turn already acted on this promoted queue item; never re-promote.
            return PromotionResult(next_proposal=None, failures=[], outcome=outcome)

    # Pass 2: validate and create the first valid queued request if none was already promoted.
    if next_proposal is None:
        if outcome.promotion_failures:
            return PromotionResult(
                next_proposal=None, failures=list(outcome.promotion_failures), outcome=outcome,
            )
        live = await proposals.get_outstanding(user, thread_id=thread_id)
        if live is not None:
            return PromotionResult(next_proposal=None, failures=[], outcome=outcome)

        for idx, raw_head in enumerate(queue):
            head = {**deepcopy(raw_head), "expires_at": fresh_deadline}
            asks = missing_fields(head)
            if asks:
                failures.append(
                    PromotionFailure(
                        kind=head["kind"],
                        when=spoken_when(head),
                        reason=f"missing_{asks[0]}",
                        nearest=[],
                    )
                )
                continue
            checked = await validator.validate(user, head, asked_at=asked_at)
            if checked["status"] == "invalid":
                reason = _invalid_reason(checked)
                nearest = [Moment(**m) for m in (checked.get("nearest") or [])]
                failures.append(
                    PromotionFailure(
                        kind=head["kind"],
                        when=spoken_when(head),
                        reason=reason,
                        nearest=nearest,
                    )
                )
                continue

            remaining = [{**deepcopy(q), "expires_at": fresh_deadline} for q in queue[idx + 1:]]
            recovery = {
                "request": {**head, "next_requests": remaining},
                "commit_turn_id": None,
                "dropped_reported": False,
            }
            try:
                created = await proposals.create_from_intent(
                    user,
                    thread_id=thread_id,
                    intent=head,
                    validated=checked,
                    recovery=recovery,
                    asked_at=asked_at,
                )
            except PendingProposalConflict:
                holder.mark_stale()
                return PromotionResult(next_proposal=None, failures=failures, outcome=outcome)
            holder.mark_stale()
            next_proposal = created if created.status == "pending" else None
            break

    updated_outcome = outcome
    if failures and not outcome.promotion_failures:
        updated_outcome = outcome.model_copy(update={"promotion_failures": failures})
        await ledger.set_decision(turn_id, updated_outcome)

    return PromotionResult(next_proposal=next_proposal, failures=failures, outcome=updated_outcome)
