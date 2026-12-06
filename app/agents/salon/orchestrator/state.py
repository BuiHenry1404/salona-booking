"""Checkpointed native booking intent and per-invocation salon context."""
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Literal, Optional

from langchain.agents import AgentState
from typing_extensions import NotRequired

from app.agents.salon.shared.schemas import PendingOutcome


class SalonState(AgentState[dict]):
    """Current turn controls and durable booking state."""

    turn_id: NotRequired[str]
    turn_kind: NotRequired[Literal["typed", "button"]]
    pending_decided: NotRequired[bool]
    pending_outcome: NotRequired[Optional[dict]]
    verify_retries: NotRequired[int]
    retime_revision: NotRequired[Optional[dict]]
    dropped_notices: NotRequired[list[str]]
    dropped_proposal_ids: NotRequired[list[str]]

    booking_intent: NotRequired[Optional[dict]]
    last_customer_at: NotRequired[Optional[str]]
    booking_committed_turn_id: NotRequired[Optional[str]]
    booking_control_result: NotRequired[Optional[dict]]
    booking_commit_result: NotRequired[Optional[dict]]
    # UI projection of the proposal persisted in Mongo.
    proposal_interrupt_payload: NotRequired[Optional[dict]]


@dataclass
class SalonContext:
    """`context_schema` of `create_agent` — per-invocation, never persisted."""

    user_id: str
    turn_id: str
    thread_id: str
    asked_at: datetime
    question: str                    # what the customer typed; "" on a button press
    preset: Optional[PendingOutcome]  # the button's decision; None when the customer typed
    mark_protected: Optional[Callable[[], None]] = None


class SalonGraphState(SalonState):
    """The child returns its complete history, including summaries and removals.

    The outer nodes run sequentially, so store its returned lists as snapshots.
    Accumulating and merging parallel tool updates belongs to the child.
    """

    messages: list
    prepare_only: NotRequired[bool]
    prepared_turn_id: NotRequired[Optional[str]]
    resume_turn_id: NotRequired[Optional[str]]
    resume_request: NotRequired[Optional[dict]]
    decision_action: NotRequired[Optional[str]]
    decision_target: NotRequired[Optional[str]]
    entry_route: NotRequired[str]
    verify_route: NotRequired[str]
