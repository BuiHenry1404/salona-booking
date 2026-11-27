"""Validate public control-tool arguments and decision ordering."""
from __future__ import annotations

import json
from collections.abc import Awaitable
from typing import Any, Callable

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from pydantic import ValidationError

from app.agents.salon.orchestrator.middleware.turns import hint_codes
from app.agents.salon.orchestrator.state import SalonState
from app.agents.salon.shared.context import SnapshotHolder

# Từ `shared/`, không qua `orchestrator/tools.py`: tools.py import
# `middleware/budget.py`, import ngược lại sẽ thành vòng.
from app.agents.salon.shared.tool_names import CONTROL_TOOLS
from app.core.logging import get_logger

logger = get_logger(__name__)

# Tool giao việc → tên agent con (khoá phiên chờ, `failed_calls`).
_TASK_AGENTS = {
    "appointment_task": "appointment",
    "shop_info_task": "shop_info",
    "service_task": "service",
}

_HINTS = {
    "rewrite_tool_forbidden": "Use the existing results to rewrite the outcome.",
    "bad_args": "Arguments do not match the tool schema. Send every parameter with the right "
                "type (use null for an empty optional value).",
    "no_pending": "There is no pending proposal to decide.",
    "already_decided": "The pending proposal was already decided in this turn. Do not call "
                       "decide_pending again.",
    "retry_exhausted": "This agent already failed twice this turn. Do not call it again; "
                       "answer the customer with what is known.",
    "same_agent_twice_in_round": "Only one call per agent in the same step. Put everything "
                                 "into one request.",
}

Handler = Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]]


def _refuse(request: ToolCallRequest, code: str) -> ToolMessage:
    return ToolMessage(
        content=json.dumps({"error_code": code, "hint": _HINTS[code]}),
        name=request.tool_call["name"], tool_call_id=request.tool_call["id"], status="error",
    )


def _bad_args(request: ToolCallRequest) -> bool:
    """Kiểm lại tham số theo schema strict của tool: đúng kiểu (không ép
    "yes" thành `True`), đủ khoá, không khoá lạ."""
    schema = request.tool.tool_call_schema
    args = request.tool_call.get("args")
    if not isinstance(args, dict) or set(args) - set(schema.model_fields):
        return True
    try:
        schema.model_validate(args, strict=True)
    except ValidationError:
        return True
    return False


def _earlier_in_round(request: ToolCallRequest, state: dict) -> bool:
    """Trong AIMessage phát ra call này, có call CÙNG TÊN đứng trước nó không.
    Các call cùng vòng chạy song song trên cùng một state, nên luật đếm theo
    state (đề xuất, quyết định) không thấy nhau — phải nhìn chính AIMessage."""
    call_id = request.tool_call["id"]
    name = request.tool_call["name"]
    for message in reversed(state.get("messages", [])):
        if not isinstance(message, AIMessage):
            continue
        ids = [call["id"] for call in message.tool_calls]
        if call_id not in ids:
            continue
        earlier = message.tool_calls[:ids.index(call_id)]
        return any(call["name"] == name for call in earlier)
    return False


class ToolRulesMiddleware(AgentMiddleware[SalonState, Any]):
    """Lưới an toàn bằng code cho mọi tool call của Orchestrator."""

    def __init__(self, holder: SnapshotHolder) -> None:
        super().__init__()
        self.holder = holder

    async def _violation(self, request: ToolCallRequest) -> str | None:
        name = request.tool_call["name"]
        args = request.tool_call["args"]
        state = request.state
        if state.get("guard_rewrites") and not (
                name == "decide_pending" and "must_decide_pending" in hint_codes(state["messages"])):
            return "rewrite_tool_forbidden"
        if _bad_args(request):
            return "bad_args"
        agent = _TASK_AGENTS.get(name)
        if agent and not args["request"].strip():
            return "bad_args"

        if name == "decide_pending":
            if state.get("pending_decided") or _earlier_in_round(request, state):
                return "already_decided"
            if (await self.holder.current()).pending is None:
                return "no_pending"
            return None

        failures = sum(isinstance(message, ToolMessage) and message.name == name
                       and message.status == "error" and isinstance(message.artifact, dict)
                       and message.artifact.get("turn_id") == request.runtime.context.turn_id
                       for message in state.get("messages", []))
        if agent and max(failures, state.get("failed_calls", []).count(agent)) >= 2:
            return "retry_exhausted"
        if _earlier_in_round(request, state):
            return "same_agent_twice_in_round"
        return None

    async def awrap_tool_call(self, request: ToolCallRequest, handler: Handler,
                              ) -> ToolMessage | Command:
        # Tên tool lạ: ToolNode hoãn kiểm tên tới lúc chạy — để nó tự trả lỗi.
        if request.tool is None or request.tool_call["name"] not in CONTROL_TOOLS:
            return await handler(request)
        code = await self._violation(request)
        if code is None:
            return await handler(request)
        context = request.runtime.context
        logger.info("tool_call_refused", extra={
            "user_id": context.user_id, "turn_id": context.turn_id,
            "thread_id": context.thread_id, "tool": request.tool_call["name"],
            "error_code": code,
        })
        return _refuse(request, code)
