"""Typed contracts for booking queues, re-time revisions, approval gates, and results."""

from dataclasses import dataclass, field
from typing import Annotated, Literal, Optional

from pydantic import AfterValidator, ConfigDict, StringConstraints
from typing_extensions import NotRequired, TypedDict

from app.agents.salon.shared.schemas import PendingOutcome, PromotionFailure
from app.models.proposal import Proposal

BookingKind = Literal["book", "move", "cancel"]
BookingAsk = Literal["service", "day", "time", "which_appointment", "part_of_day", "week"]
EntryRoute = Literal["orchestrator", "decision", "prepare_approval", "__end__"]
VerifyRoute = Literal["retry", "done"]
DecisionRoute = Literal["prepare_approval", "__end__"]
DecisionStatus = Literal["decided", "stale", "invalid_action"]


class ApprovalAction(TypedDict):
    action: Literal["approve", "reject", "change_time"]
    label: str


class ApprovalPayload(TypedDict):
    type: Literal["booking_proposal"]
    proposal_id: str
    kind: BookingKind
    expires_at: str
    actions: list[ApprovalAction]
    summary: str


@dataclass
class PromotionResult:
    next_proposal: Optional[Proposal] = None
    failures: list[PromotionFailure] = field(default_factory=list)
    outcome: Optional[PendingOutcome] = None


@dataclass
class DecisionResult:
    status: DecisionStatus
    outcome: Optional[PendingOutcome] = None
    next_proposal: Optional[Proposal] = None


class _MomentDict(TypedDict):
    iso: str
    spoken: str


class QueuedBookingRequest(TypedDict):
    intent_id: str
    kind: BookingKind
    service_ids: list[str]
    service_wanted: bool
    day: Optional[_MomentDict]
    held: Optional[_MomentDict]
    target_id: Optional[str]
    previous_at: Optional[_MomentDict]
    asks: list[BookingAsk]
    opened_turn_id: str
    progress_turn_id: str
    expires_at: str


class RetimeRevision(TypedDict):
    kind: Literal["book", "move"]
    day: str
    day_spoken: str
    service_ids: list[str]
    target_id: Optional[str]
    previous_at: Optional[_MomentDict]
    next_requests: list[QueuedBookingRequest]
    source_proposal_id: str
    expires_at: str


class _ResumeTD(TypedDict):
    __pydantic_config__ = ConfigDict(extra="forbid")

    action: Literal["approve", "reject", "change_time", "message"]
    client_message_id: str
    message: NotRequired[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]]


def validate_resume(response: _ResumeTD) -> _ResumeTD:
    if response["action"] == "message" and "message" not in response:
        raise ValueError("message is required when action is message")
    return response


ProposalInterruptResume = Annotated[_ResumeTD, AfterValidator(validate_resume)]
