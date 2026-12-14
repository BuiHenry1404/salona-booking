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
from app.agents.salon.turn.events import AgentEvent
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
    queues: set[asyncio.Queue] = field(default_factory=set)
    started: bool = False
    steps: list[dict] = field(default_factory=list)
    status_label: str | None = None
    streamed_text: str = ""
    closed: bool = False

    def publish(self, event: AgentEvent) -> None:
        """Update replay state atomically and fan out `event` to every live subscriber queue."""
        if event.type == "turn_started":
            self.started = True
        elif event.type == "tool_started":
            self.status_label = None
            self.steps.append({
                "name": event.data.get("name"),
                "label": event.data.get("label"),
                "done": False,
                "ok": True,
            })
        elif event.type == "tool_finished":
            name = event.data.get("name")
            for step in reversed(self.steps):
                if step["name"] == name and not step["done"]:
                    step["done"] = True
                    step["ok"] = event.data.get("ok", True)
                    break
        elif event.type == "status":
            if not self.streamed_text:
                self.status_label = event.data.get("label")
        elif event.type == "token":
            self.status_label = None
            self.streamed_text += event.data.get("text", "")
        elif event.type == "stream_reset":
            self.status_label = None
            self.streamed_text = ""

        for queue in tuple(self.queues):
            queue.put_nowait(event)

    def close(self) -> None:
        """Mark the turn closed and deliver `None` sentinel to all subscribed queues."""
        if self.closed:
            return
        self.closed = True
        for queue in tuple(self.queues):
            queue.put_nowait(None)

    def attach_subscriber(self) -> asyncio.Queue | None:
        """Atomically seed ordered catch-up events and subscribe, or return `None` if done."""
        if self.closed or (self.task is not None and self.task.done()):
            return None
        sub_queue: asyncio.Queue = asyncio.Queue()
        if self.started:
            sub_queue.put_nowait(AgentEvent("turn_started"))
        for step in self.steps:
            sub_queue.put_nowait(AgentEvent("tool_started", {"name": step["name"], "label": step["label"]}))
            if step["done"]:
                sub_queue.put_nowait(AgentEvent(
                    "tool_finished",
                    {"name": step["name"], "label": step["label"], "ok": step["ok"]},
                ))
        if self.status_label and not self.streamed_text:
            sub_queue.put_nowait(AgentEvent("status", {"label": self.status_label}))
        if self.streamed_text:
            sub_queue.put_nowait(AgentEvent("token", {"text": self.streamed_text}))
        self.queues.add(sub_queue)
        return sub_queue


def turn_segment(messages: list[BaseMessage], opener_id: str) -> list[BaseMessage]:
    """Slice messages starting from this turn's opener; empty if not yet written."""
    for index, message in enumerate(messages):
        if message.id == opener_id:
            return messages[index:]
    return []


def is_same_turn(state: dict, turn_id: str) -> bool:
    """True when the checkpointed state fields belong to this turn rather than a prior turn."""
    return state.get("turn_id") == turn_id
