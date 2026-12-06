"""Plain-dict contracts for queued requests, re-time revisions, and proposal resumes."""

from typing import Annotated, Literal, Optional

from pydantic import AfterValidator, ConfigDict, StringConstraints
from typing_extensions import NotRequired, TypedDict

BookingKind = Literal["book", "move", "cancel"]
BookingAsk = Literal["service", "day", "time", "which_appointment", "part_of_day", "week"]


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
