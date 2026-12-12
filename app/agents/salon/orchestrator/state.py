"""Checkpointed per-turn controls and per-invocation salon context."""
import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Literal, Optional

from langchain.agents import AgentState
from typing_extensions import NotRequired

from app.agents.salon.booking.contracts import (
    ApprovalPayload,
    DecisionRoute,
    DecisionStatus,
    EntryRoute,
    VerifyRoute,
)
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.shared.schemas import PendingOutcome
from app.models.user import User


class SalonState(AgentState[dict]):
    """Per-turn controls; conversation messages are the only cross-turn memory."""

    turn_id: NotRequired[str]
    turn_kind: NotRequired[Literal["typed", "button"]]
    verify_retries: NotRequired[int]
    dropped_notices: NotRequired[list[str]]
    dropped_proposal_ids: NotRequired[list[str]]
    dropped_retime_proposal_ids: NotRequired[list[str]]
    last_customer_at: NotRequired[Optional[str]]
    # Ephemeral UI projection built fresh from Mongo in prepare_approval before interrupt().
    proposal_interrupt_payload: NotRequired[Optional[ApprovalPayload]]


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
    user: Optional[User] = None
    holder: Optional[SnapshotHolder] = None
    turn_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    cancel_gates: dict[frozenset[str], dict[str, Any]] = field(default_factory=dict)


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
    decision_action: NotRequired[Optional[Literal["approve", "reject", "change_time"]]]
    decision_target: NotRequired[Optional[str]]
    decision_status: NotRequired[Optional[DecisionStatus]]
    entry_route: NotRequired[EntryRoute]
    verify_route: NotRequired[VerifyRoute]
    decision_route: NotRequired[DecisionRoute]
