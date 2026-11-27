"""Prepare a pending proposal through the same validator and writer used in chat."""
from uuid import uuid4

from app.core.clock import now_utc, to_local
from app.services.proposal import ProposalService
from app.services.proposal_validator import ProposalValidator


async def prepare_proposal(db, user, kind, at, *, thread_id, service_ids=None, target=None):
    intent = {
        "intent_id": str(uuid4()), "kind": kind,
        "day": {"iso": to_local(at).date().isoformat()}, "held": {"iso": at.isoformat()},
        "service_ids": service_ids or [], "service_wanted": bool(service_ids),
        "target_id": str(target.id) if target else None,
        "previous_at": {"iso": target.start_at.isoformat()} if target else None,
    }
    checked = await ProposalValidator(db).validate(user, intent, asked_at=now_utc())
    return await ProposalService(db).create_from_intent(
        user, thread_id=thread_id, intent=intent, validated=checked)
