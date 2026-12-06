"""Turn boundary helpers shared across turn_start, context, tool_rules, and verify."""
from __future__ import annotations

from collections.abc import Sequence

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    RemoveMessage,
    ToolMessage,
)

from app.agents.salon.shared.artifacts import (
    BUTTON_MARK,
    SUMMARY_SOURCE,
    VERIFY_HINT_MARK,
    is_summary,
    is_verify_hint,
    opens_turn,
    turn_openers,
)

_PROPOSE_TOOL_NAMES = frozenset({"propose_book", "propose_move", "propose_cancel"})

# Transitional aliases/stubs kept ONLY until Task 7 deletes reply_guard.py and migrates turn/run.py.
GUARD_HINT_MARK = VERIFY_HINT_MARK
is_guard_hint = is_verify_hint

__all__ = [
    "BUTTON_MARK",
    "GUARD_HINT_MARK",
    "SUMMARY_SOURCE",
    "VERIFY_HINT_MARK",
    "allow_propose_on_retry",
    "call_ids",
    "clean_model_output",
    "current_question",
    "current_turn_start",
    "final_reply",
    "has_calls",
    "hint_codes",
    "is_button",
    "is_customer_text",
    "is_guard_hint",
    "is_summary",
    "is_verify_hint",
    "opens_turn",
    "previous_replies",
    "previous_segments",
    "rewrite_propose_already_ran",
    "turn_openers",
    "waiting_for_tools",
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


def hint_codes(messages: Sequence[BaseMessage]) -> list[str]:
    """Rejection codes from the latest verify hint (empty if none)."""
    for message in reversed(messages):
        if is_verify_hint(message):
            return list(message.additional_kwargs[VERIFY_HINT_MARK])
    return []


def rewrite_propose_already_ran(messages: Sequence[BaseMessage]) -> bool:
    """Return True if any propose_* ToolMessage appears after VERIFY_HINT_MARK in the current turn."""
    segment = messages[current_turn_start(messages):]
    hint_idx = next((i for i in range(len(segment) - 1, -1, -1) if is_verify_hint(segment[i])), None)
    if hint_idx is None:
        return False
    return any(isinstance(m, ToolMessage) and m.name in _PROPOSE_TOOL_NAMES for m in segment[hint_idx + 1:])


def allow_propose_on_retry(messages: Sequence[BaseMessage], *, turn_id: str, codes: Sequence[str]) -> bool:
    """Allow a single round of propose_* calls on verify retry only when a card-missing/completed violation occurred."""
    has_turn_prop = any(
        isinstance(m, ToolMessage)
        and isinstance(m.artifact, dict)
        and m.artifact.get("turn_id") == turn_id
        and m.artifact.get("domain") == "proposal"
        and m.artifact.get("status") == "proposed"
        for m in messages
    )
    return (
        any(c in {"claims_card_missing", "claims_completed"} for c in codes)
        and not has_turn_prop
        and not rewrite_propose_already_ran(messages)
    )


def waiting_for_tools(state: dict) -> bool:
    """Transitional stub until Task 7 deletes reply_guard.py."""
    return False


def clean_model_output(messages: Sequence[BaseMessage]) -> list[RemoveMessage]:
    """Transitional stub until Task 7 migrates turn/run.py and deletes reply_guard.py."""
    segment = messages[current_turn_start(messages):]
    return [
        RemoveMessage(id=m.id)
        for m in segment
        if m.id is not None and (is_verify_hint(m) or (isinstance(m, AIMessage) and not m.tool_calls))
    ]
