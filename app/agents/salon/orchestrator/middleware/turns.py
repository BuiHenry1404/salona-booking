"""Ranh giới lượt trong `messages` của thread (spec §3.4, §3.5) — dùng chung
cho đầu lượt, bối cảnh và guard, để ba nơi hiểu "câu khách" / "lượt" một kiểu.

Thread giữ ĐỦ lịch sử cả cuộc trò chuyện; một lượt bắt đầu ở một HumanMessage
**mở lượt**: câu khách gõ, hoặc HumanMessage do code dựng cho lượt nút bấm
(`additional_kwargs["salon_button"]`). Hai loại HumanMessage KHÔNG mở lượt:
lời nhắc của guard (`GUARD_HINT_MARK`) và bản tóm tắt của
`SummarizationMiddleware` (`lc_source == "summarization"`).
"""
from __future__ import annotations

from typing import Optional, Sequence

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    RemoveMessage,
    ToolMessage,
)

# Khoá `additional_kwargs` trên HumanMessage nhắc lỗi của guard; giá trị là
# danh sách mã từ chối (đọc lại ở `ContextMiddleware` để chọn tool cho lần viết lại).
GUARD_HINT_MARK = "salon_guard_hint"
BUTTON_MARK = "salon_button"
SUMMARY_SOURCE = "summarization"


def is_guard_hint(message: BaseMessage) -> bool:
    return isinstance(message, HumanMessage) and GUARD_HINT_MARK in message.additional_kwargs


def is_summary(message: BaseMessage) -> bool:
    return (isinstance(message, HumanMessage)
            and message.additional_kwargs.get("lc_source") == SUMMARY_SOURCE)


def is_button(message: BaseMessage) -> bool:
    return isinstance(message, HumanMessage) and bool(message.additional_kwargs.get(BUTTON_MARK))


def opens_turn(message: BaseMessage) -> bool:
    return isinstance(message, HumanMessage) and not is_guard_hint(message) and not is_summary(message)


def is_customer_text(message: BaseMessage) -> bool:
    """Chữ khách gõ — luôn bọc nhãn untrusted khi gửi model, là `question` của guard."""
    return opens_turn(message) and not is_button(message)


def turn_openers(messages: Sequence[BaseMessage]) -> list[int]:
    return [i for i, message in enumerate(messages) if opens_turn(message)]


def current_turn_start(messages: Sequence[BaseMessage]) -> int:
    """Vị trí message mở lượt hiện tại; không có thì 0 (cả thread là lượt này)."""
    openers = turn_openers(messages)
    return openers[-1] if openers else 0


def has_calls(message: BaseMessage) -> bool:
    """AIMessage có tool call — kể cả `invalid_tool_calls` (tham số hỏng):
    `langchain_openai` gửi chúng lên như tool call, nên chúng cũng cần ToolMessage."""
    return isinstance(message, AIMessage) and bool(message.tool_calls or message.invalid_tool_calls)


def call_ids(message: AIMessage) -> set[str]:
    return {call["id"] for call in [*message.tool_calls, *message.invalid_tool_calls]
            if call.get("id")}


def final_reply(segment: Sequence[BaseMessage]) -> Optional[AIMessage]:
    """Câu trả lời cuối của một lượt: AIMessage KHÔNG tool call (hợp lệ hay
    hỏng) cuối cùng. Lượt bị cắt sau một ToolMessage thì không có (gửi một
    AIMessage có tool call mà thiếu ToolMessage là lỗi 400, bẫy 13)."""
    for message in reversed(segment):
        if isinstance(message, AIMessage) and not has_calls(message):
            return message
    return None


def previous_segments(messages: Sequence[BaseMessage]) -> list[list[BaseMessage]]:
    """Các lượt trước lượt hiện tại, mỗi lượt bắt đầu ở message mở lượt của nó."""
    openers = turn_openers(messages)
    return [list(messages[a:b]) for a, b in zip(openers, openers[1:])]


def previous_replies(messages: Sequence[BaseMessage]) -> list[str]:
    """Câu trả lời cuối của các lượt trước (guard kiểm lặp câu)."""
    replies = []
    for segment in previous_segments(messages):
        reply = final_reply(segment)
        if reply is not None and reply.text:
            replies.append(reply.text)
    return replies


def current_question(messages: Sequence[BaseMessage]) -> str:
    """Chữ khách của lượt hiện tại; lượt nút bấm (message do code dựng) → ""."""
    openers = turn_openers(messages)
    if not openers or not is_customer_text(messages[openers[-1]]):
        return ""
    return messages[openers[-1]].text


def hint_codes(messages: Sequence[BaseMessage]) -> list[str]:
    """Mã từ chối của lời nhắc guard mới nhất (rỗng nếu không có)."""
    for message in reversed(messages):
        if is_guard_hint(message):
            return list(message.additional_kwargs[GUARD_HINT_MARK])
    return []


OUTCOME_TOOL = "TurnOutcomeDict"


def waiting_for_tools(state: dict) -> bool:
    """Leave domain calls and answered ToolStrategy validation errors on their native edges."""
    messages = state["messages"]
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if not isinstance(message, AIMessage):
            continue
        answered = {m.tool_call_id for m in messages[index + 1:] if isinstance(m, ToolMessage)}
        return any(c["name"] != OUTCOME_TOOL for c in message.tool_calls) or (
            not state.get("structured_response")
            and any(c["name"] == OUTCOME_TOOL and c["id"] in answered for c in message.tool_calls)
        )
    return False


def clean_model_output(messages: Sequence[BaseMessage]) -> list[RemoveMessage]:
    """Remove draft replies, validation pairs and hints, retaining this turn's domain evidence."""
    segment = messages[current_turn_start(messages):]
    ids = {call["id"] for m in segment if isinstance(m, AIMessage)
           for call in [*m.tool_calls, *m.invalid_tool_calls] if call["name"] == OUTCOME_TOOL}
    return [RemoveMessage(id=m.id) for m in segment if is_guard_hint(m)
            or isinstance(m, ToolMessage) and m.tool_call_id in ids
            or isinstance(m, AIMessage) and (not m.tool_calls or call_ids(m) <= ids)]
