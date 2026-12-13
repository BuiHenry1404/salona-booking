"""Turn boundary helpers shared across turn_start, context, and finalize_reply."""
from __future__ import annotations

from collections.abc import Sequence

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
)

from app.agents.salon.shared.artifacts import (
    BUTTON_MARK,
    SUMMARY_SOURCE,
    is_summary,
    is_verify_hint,
    opens_turn,
    turn_openers,
)

__all__ = [
    "BUTTON_MARK",
    "SUMMARY_SOURCE",
    "call_ids",
    "current_question",
    "current_turn_start",
    "final_reply",
    "has_calls",
    "is_button",
    "is_customer_text",
    "is_summary",
    "is_verify_hint",
    "opens_turn",
    "previous_replies",
    "previous_segments",
    "turn_openers",
]


def is_button(message: BaseMessage) -> bool:
    return isinstance(message, HumanMessage) and bool(message.additional_kwargs.get(BUTTON_MARK))


def is_customer_text(message: BaseMessage) -> bool:
    """Customer typed text — wrapped as untrusted when sent to the model."""
    return opens_turn(message) and not is_button(message)


def current_turn_start(messages: Sequence[BaseMessage]) -> int:
    """Index of the current turn opener; 0 if none yet."""
    openers = turn_openers(messages)
    return openers[-1] if openers else 0


def has_calls(message: BaseMessage) -> bool:
    """AIMessage with tool calls (including invalid_tool_calls)."""
    return isinstance(message, AIMessage) and bool(message.tool_calls or message.invalid_tool_calls)


def call_ids(message: AIMessage) -> set[str]:
    return {
        call["id"]
        for call in [*message.tool_calls, *message.invalid_tool_calls]
        if call.get("id")
    }


def final_reply(segment: Sequence[BaseMessage]) -> AIMessage | None:
    """Last non-tool-call AIMessage in a turn segment."""
    for message in reversed(segment):
        if isinstance(message, AIMessage) and not has_calls(message):
            return message
    return None


def previous_segments(messages: Sequence[BaseMessage]) -> list[list[BaseMessage]]:
    """Completed turn segments before the current turn."""
    openers = turn_openers(messages)
    return [list(messages[a:b]) for a, b in zip(openers, openers[1:])]


def previous_replies(messages: Sequence[BaseMessage]) -> list[str]:
    """Final replies from prior turns."""
    replies = []
    for segment in previous_segments(messages):
        reply = final_reply(segment)
        if reply is not None and reply.text:
            replies.append(reply.text)
    return replies


def current_question(messages: Sequence[BaseMessage]) -> str:
    """Customer text for the current turn; "" for button turns."""
    openers = turn_openers(messages)
    if not openers or not is_customer_text(messages[openers[-1]]):
        return ""
    return messages[openers[-1]].text
