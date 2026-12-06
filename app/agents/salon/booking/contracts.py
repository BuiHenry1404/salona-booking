"""Plain-dict contracts for booking outcomes, queued requests, and proposal resumes."""

from datetime import date
from typing import Annotated, Literal, Optional

from pydantic import AfterValidator, ConfigDict, Field, StringConstraints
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


class BookingMutationDict(TypedDict):
    transition: Annotated[
        Literal["open", "continue", "replace"],
        Field(
            description=(
                "open: MUST use whenever no active booking_intent exists (including moving or "
                "cancelling an Upcoming appointment); continue: ONLY when an active booking_intent "
                "already exists (must keep the same kind); replace: ONLY to supersede an "
                "already-active draft booking_intent."
            ),
        ),
    ]
    kind: Annotated[
        BookingKind,
        Field(description="Booking operation: book, move, or cancel."),
    ]
    service_wanted: Annotated[
        bool,
        Field(description="True for book with a service; False for book without a service, move, or cancel."),
    ]
    service_action: Annotated[
        Literal["keep", "set", "add", "clear"],
        Field(
            description=(
                "keep: keep services from active booking_intent; set: replace with service_ids "
                "from THIS turn; add: append service_ids from THIS turn; clear: no services."
            ),
        ),
    ]
    service_ids: Annotated[
        list[str],
        Field(
            description=(
                "ONLY service IDs returned by service_task in THIS turn. MUST be [] when "
                "service_action is 'keep' or 'clear'."
            ),
        ),
    ]
    time_action: Annotated[
        Literal["keep", "set", "clear"],
        Field(
            description=(
                "keep: keep existing held time on continue (or no time chosen yet); set: set "
                "start_at from a verified hold_slot THIS turn; clear: drop any previously held time "
                "when the customer abandoned it (e.g. approximate or taken new time on the same day, or cancel)."
            ),
        ),
    ]
    day: Annotated[
        Optional[str],
        Field(
            description=(
                "YYYY-MM-DD from parse_time in THIS turn (used to save a day before hold_slot). "
                "Set null if unchanged."
            ),
        ),
    ]
    start_at: Annotated[
        Optional[str],
        Field(
            description=(
                "Exact ISO datetime copied from a successful hold_slot result in THIS turn. "
                "Required when time_action='set'; MUST be null when time_action is 'keep' or 'clear'."
            ),
        ),
    ]
    target_id: Annotated[
        Optional[str],
        Field(
            description=(
                "Exact appointment_id copied from resolve_target in THIS turn. Leave null on "
                "transition='continue' when keeping target_id already in active booking_intent."
            ),
        ),
    ]


def _validate_mutation(mutation: BookingMutationDict) -> BookingMutationDict:
    kind = mutation["kind"]
    wanted = mutation["service_wanted"]
    service_action = mutation["service_action"]
    service_ids = mutation["service_ids"]
    time_action = mutation["time_action"]
    day = mutation["day"]
    start_at = mutation["start_at"]
    target_id = mutation["target_id"]

    if kind == "book":
        if wanted != (service_action != "clear"):
            raise ValueError("book requires service_wanted unless service_action is clear")
        if target_id is not None:
            raise ValueError("book cannot set target_id")
    elif kind == "move":
        if wanted or service_action == "clear":
            raise ValueError("move requires service_wanted=false and service_action keep, set or add")
    elif kind == "cancel":
        if (
            wanted
            or service_action != "clear"
            or service_ids
            or time_action != "clear"
            or day is not None
            or start_at is not None
        ):
            raise ValueError(
                "cancel requires service_wanted=false, service_action=clear, empty service_ids, "
                "time_action=clear, day=null and start_at=null"
            )
    if bool(service_ids) != (service_action in ("set", "add")):
        raise ValueError("service_ids must be non-empty iff service_action is set or add")
    if (start_at is not None) != (time_action == "set"):
        raise ValueError("start_at must be present iff time_action is set")
    if day is not None:
        try:
            parsed_day = date.fromisoformat(day)
        except ValueError as exc:
            raise ValueError("day must be valid YYYY-MM-DD") from exc
        if day != parsed_day.isoformat():
            raise ValueError("day must use YYYY-MM-DD format")
    return mutation


class BookingDecisionDict(TypedDict):
    action: Annotated[
        Literal["keep", "apply", "clear"],
        Field(
            description=(
                "keep: pure inquiry, unchanged, or after decide_pending approve/reject (already handled); "
                "apply: open or update booking_intent (including partial progress like day/service before hold_slot); "
                "clear: cancel/pause active booking_intent."
            ),
        ),
    ]
    mutations: Annotated[
        list[Annotated[BookingMutationDict, AfterValidator(_validate_mutation)]],
        Field(
            description=(
                "Ordered list of booking mutations matching customer order; non-empty only when "
                "action='apply', empty otherwise."
            ),
        ),
    ]
    clear_reason: Annotated[
        Optional[Literal["customer_cancelled", "customer_paused"]],
        Field(
            description=(
                "Required when action='clear' ('customer_cancelled' or 'customer_paused'); "
                "must be null otherwise."
            ),
        ),
    ]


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
    reply: Annotated[
        str,
        Field(description="Customer-facing Vietnamese reply grounded in this turn's verified facts."),
    ]
    booking: Annotated[
        BookingDecisionDict,
        AfterValidator(_validate_decision),
        Field(description="Booking decision and mutations for this turn."),
    ]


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
