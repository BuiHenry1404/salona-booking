"""Shared turn-boundary types, constants, and message-segment helpers."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from langchain_core.messages import BaseMessage
from langgraph.graph.state import CompiledStateGraph
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.salon.orchestrator.state import SalonContext
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.shared.ledger import EndedBy, TurnLedger
from app.agents.salon.shared.schemas import TurnFact
from app.models.user import User

TURN_ERROR_MESSAGE = "Máy đang bận chút xíu, anh chị nhắn lại giúp em nhé."
CUSTOMER_TEXT_MAX_CHARS = 1000
BUTTON_LABELS = {"approve": "Đồng ý", "reject": "Không", "change_time": "Chọn giờ khác"}
CODE_SOURCE = {"salon_source": "code"}


@dataclass(frozen=True)
class ButtonReply:
    proposal_id: str
    decision: Literal["yes", "no"]


@dataclass(frozen=True)
class ResumeAction:
    action: Literal["approve", "reject", "change_time"]


@dataclass
class TurnAnswer:
    text: str
    source: Literal["llm", "code"]
    ended_by: EndedBy
    facts: list[TurnFact] = field(default_factory=list)


class TurnRejected(Exception):
    def __init__(self, code: str):
        self.code = code


@dataclass
class TurnHandle:
    db: AsyncIOMotorDatabase
    user: User
    turn_id: str
    thread_id: str
    asked_at: datetime
    kind: Literal["typed", "button"]
    ledger: TurnLedger
    holder: SnapshotHolder
    agent: CompiledStateGraph
    config: dict
    mark_protected: Callable[[], None] | None = None

    @property
    def ids(self) -> dict[str, str]:
        return {"user_id": str(self.user.id), "turn_id": self.turn_id, "thread_id": self.thread_id}

    @property
    def opener_id(self) -> str:
        """Message id opening this turn inside the checkpoint history."""
        return f"turn-{self.turn_id}"

    def context(self, *, question: str) -> SalonContext:
        return SalonContext(
            user_id=str(self.user.id),
            turn_id=self.turn_id,
            thread_id=self.thread_id,
            asked_at=self.asked_at,
            question=question,
            preset=None,
            mark_protected=self.mark_protected,
            user=self.user,
            holder=self.holder,
        )


@dataclass
class RunningTurn:
    turn_id: str
    protected: bool
    task: asyncio.Task | None = None
    subscribers: int = 0
    admitted: asyncio.Event = field(default_factory=asyncio.Event)


def turn_segment(messages: list[BaseMessage], opener_id: str) -> list[BaseMessage]:
    """Slice messages starting from this turn's opener; empty if not yet written."""
    for index, message in enumerate(messages):
        if message.id == opener_id:
            return messages[index:]
    return []


def is_same_turn(state: dict, turn_id: str) -> bool:
    """True when the checkpointed state fields belong to this turn rather than a prior turn."""
    return state.get("turn_id") == turn_id
