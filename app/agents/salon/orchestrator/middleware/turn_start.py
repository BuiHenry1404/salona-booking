"""Repair incomplete tool exchanges before the receptionist reads history."""
from __future__ import annotations

from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import BaseMessage, RemoveMessage, ToolMessage
from langgraph.runtime import Runtime

from app.agents.salon.orchestrator.middleware.turns import (
    call_ids,
    current_turn_start,
    has_calls,
    is_verify_hint,
)
from app.agents.salon.orchestrator.state import SalonContext, SalonState
from app.core.logging import get_logger

logger = get_logger(__name__)


def broken_message_ids(messages: list[BaseMessage], *, drop_verify_hints: bool = True) -> list[str]:
    """IDs of messages to drop so the thread is valid again, in thread order."""
    answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
    drop: set[str] = set()
    dropped_calls: set[str] = set()
    live_calls: set[str] = set()
    for message in messages:
        if not has_calls(message):
            continue
        # Tính cả `invalid_tool_calls` — câu trả lời kèm tool call hỏng mà
        # không có ToolMessage cũng làm Azure trả 400 (review Task 13).
        ids = call_ids(message)
        if ids - answered:
            drop.add(message.id)
            dropped_calls |= ids
        else:
            live_calls |= ids
    start = current_turn_start(messages)
    for index, message in enumerate(messages):
        if isinstance(message, ToolMessage) and (
            message.tool_call_id in dropped_calls or message.tool_call_id not in live_calls
        ):
            drop.add(message.id)
        elif is_verify_hint(message) and (index < start or drop_verify_hints):
            drop.add(message.id)
    # Chỉ id CÓ trong thread — xoá id lạ là lỗi trong `add_messages`.
    return [m.id for m in messages if m.id is not None and m.id in drop]


class TurnStartMiddleware(AgentMiddleware[SalonState, SalonContext]):
    """Remove incomplete exchanges left by an interrupted model turn."""

    async def abefore_agent(
        self,
        state: SalonState,
        runtime: Runtime[SalonContext],
    ) -> dict[str, Any] | None:
        context = runtime.context
        broken = broken_message_ids(
            state["messages"],
            drop_verify_hints=not state.get("verify_retries"),
        )
        if broken:
            logger.info(
                "thread_repaired",
                extra={
                    "user_id": context.user_id,
                    "turn_id": context.turn_id,
                    "thread_id": context.thread_id,
                    "removed": len(broken),
                },
            )
            return {"messages": [RemoveMessage(id=message_id) for message_id in broken]}
        return None
