"""Turn UI events for streaming tokens, status transitions, tool labels, and approvals."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class AgentEvent:
    type: str
    data: dict = field(default_factory=dict)


POST_TOOL_STATUS_LABEL = "Đang đối chiếu dữ liệu…"

# Tên tool (Orchestrator + agent con) → nhãn cho khách. Thêm tool mới mà muốn
# khách thấy thì thêm dòng ở đây.
TOOL_LABELS: dict[str, str] = {
    # Orchestrator giao việc
    "appointment_task": "Đang xem lịch hẹn…",
    "shop_info_task": "Đang xem thông tin tiệm…",
    "service_task": "Đang xem dịch vụ và bảng giá…",
    "propose_book": "Đang chuẩn bị đề xuất…",
    "propose_move": "Đang chuẩn bị đề xuất…",
    "propose_cancel": "Đang chuẩn bị đề xuất…",
    # dùng chung
    "parse_time": "Đang xem lịch…",
    # agent Đặt lịch
    "find_free_slots": "Đang xem lịch trống…",
    "list_my_appointments": "Đang xem lịch của anh chị…",
    "hold_slot": "Đang kiểm tra giờ hẹn…",
    "resolve_target": "Đang tìm lịch hẹn…",
    # agent Thông tin tiệm
    "get_shop_hours": "Đang xem giờ mở cửa…",
    "get_shop_status": "Đang xem tiệm có rảnh không…",
    "is_open_at": "Đang xem giờ mở cửa…",
    # agent Dịch vụ & giá
    "search_services": "Đang tìm dịch vụ…",
    "get_service": "Đang xem bảng giá…",
    "list_services": "Đang xem bảng giá…",
}


def tool_event(raw: dict[str, Any]) -> AgentEvent | None:
    """Một sự kiện `astream_events` v2 → `tool_started` / `tool_finished`, hoặc
    `None` (mọi sự kiện khác, kể cả `on_chat_model_stream`)."""
    name = raw.get("name")
    label = TOOL_LABELS.get(name) if isinstance(name, str) else None
    if label is None:
        return None
    kind = raw.get("event")
    if kind == "on_tool_start":
        return AgentEvent("tool_started", {"name": name, "label": label})
    if kind == "on_tool_end":
        return AgentEvent("tool_finished", {"name": name, "label": label, "ok": True})
    if kind == "on_tool_error":
        return AgentEvent("tool_finished", {"name": name, "label": label, "ok": False})
    return None


def extract_chunk_text(chunk: Any) -> str:
    """Extract visible assistant text from a streaming chunk (`str` or list of text blocks)."""
    if chunk is None:
        return ""
    content = chunk.get("content") if isinstance(chunk, dict) else getattr(chunk, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif (
                isinstance(block, dict)
                and block.get("type") in (None, "text")
                and isinstance(block.get("text"), str)
            ):
                parts.append(block["text"])
        return "".join(parts)
    return ""


def chunk_has_tool_calls(chunk: Any) -> bool:
    """True when a streaming chunk carries tool-call deltas."""
    if chunk is None:
        return False
    if isinstance(chunk, dict):
        return bool(chunk.get("tool_call_chunks"))
    return bool(getattr(chunk, "tool_call_chunks", None))


def current_interrupt(snapshot) -> dict | None:
    """Public JSON projection of the single active approval gate."""
    if not snapshot.interrupts:
        return None
    current, = snapshot.interrupts
    return {"id": current.id, "value": current.value}
