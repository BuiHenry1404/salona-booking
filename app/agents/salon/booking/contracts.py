"""Plain-dict contracts for booking outcomes, queued requests, and proposal resumes."""

from typing import Annotated, Literal, Optional

from pydantic import AfterValidator, ConfigDict, Field, StringConstraints
from typing_extensions import NotRequired, TypedDict

EvidenceRef = Annotated[str, Field(pattern=r"^(svc|day|hold|tgt)_[a-z0-9]{4,8}_[1-9][0-9]*$")]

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


class BookingMutationDict(TypedDict):
    transition: Literal["open", "continue", "replace"]
    kind: BookingKind
    service_wanted: bool
    service_action: Literal["keep", "set", "add", "clear"]
    service_refs: list[EvidenceRef]
    appointment_refs: list[EvidenceRef]


def _validate_mutation(mutation: BookingMutationDict) -> BookingMutationDict:
    kind = mutation["kind"]
    wanted = mutation["service_wanted"]
    action = mutation["service_action"]
    refs = mutation["service_refs"]

    if kind == "book" and wanted != (action != "clear"):
        raise ValueError("book requires service_wanted unless service_action is clear")
    if kind == "move" and (wanted or action == "clear"):
        raise ValueError("move requires service_wanted=false and service_action keep, set or add")
    if kind == "cancel" and (wanted or action != "clear" or refs):
        raise ValueError("cancel requires service_wanted=false, service_action=clear and no service refs")
    if sum(ref.startswith("hold_") for ref in mutation["appointment_refs"]) > 1:
        raise ValueError("a mutation accepts at most one hold ref")
    return mutation


class BookingDecisionDict(TypedDict):
    action: Literal["keep", "apply", "clear"]
    mutations: list[Annotated[BookingMutationDict, AfterValidator(_validate_mutation)]]
    clear_reason: Optional[Literal["customer_cancelled", "customer_paused"]]


def _validate_decision(decision: BookingDecisionDict) -> BookingDecisionDict:
    action = decision["action"]
    mutations = decision["mutations"]
    clear_reason = decision["clear_reason"]

    if bool(mutations) != (action == "apply"):
        raise ValueError("mutations must be non-empty for apply and empty otherwise")
    if (clear_reason is not None) != (action == "clear"):
        raise ValueError("clear_reason is required for clear and must be null otherwise")
    if any(mutation["transition"] != "open" for mutation in mutations[1:]):
        raise ValueError("each mutation after the first must use transition=open")
    return decision


class TurnOutcomeDict(TypedDict):
    reply: str
    booking: Annotated[BookingDecisionDict, AfterValidator(_validate_decision)]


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
