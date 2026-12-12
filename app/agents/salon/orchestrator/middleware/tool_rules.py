"""Validate public control-tool arguments and enforce per-AIMessage cancel-first order."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable
from typing import Any, Callable

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from pydantic import ValidationError

from app.agents.salon.orchestrator.middleware.turns import (
    allow_propose_on_retry,
    hint_codes,
)
from app.agents.salon.orchestrator.state import SalonState
from app.agents.salon.orchestrator.verify import has_machine_timestamp
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.shared.tool_names import CONTROL_TOOLS
from app.core.logging import get_logger

logger = get_logger(__name__)

_TASK_AGENTS = {
    "appointment_task": "appointment",
    "shop_info_task": "shop_info",
    "service_task": "service",
}
_PROPOSE_TOOLS = frozenset({"propose_book", "propose_move", "propose_cancel"})
_ISO_REQUEST_HINT = (
    "Use the customer's own date and time words in request; "
    "never put computed dates, ISO strings, or HH:MM:SS."
)

_HINTS = {
    "rewrite_tool_forbidden": "Use the existing results to rewrite the reply.",
    "bad_args": (
        "Arguments do not match the tool schema. Send every parameter with the right "
        "type (use null for an empty optional value)."
    ),
    "retry_exhausted": (
        "This agent already failed twice this turn. Do not call it again; "
        "answer the customer with what is known."
    ),
}

Handler = Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]]


def _refuse(request: ToolCallRequest, code: str, *, hint: str | None = None) -> ToolMessage:
    return ToolMessage(
        content=json.dumps({"error_code": code, "hint": hint or _HINTS[code]}),
        name=request.tool_call["name"],
        tool_call_id=request.tool_call["id"],
        status="error",
    )


def _bad_args(request: ToolCallRequest) -> bool:
    """Validate arguments strictly against the tool schema."""
    schema = request.tool.tool_call_schema
    args = request.tool_call.get("args")
    if not isinstance(args, dict) or set(args) - set(schema.model_fields):
        return True
    try:
        schema.model_validate(args, strict=True)
    except ValidationError:
        return True
    return False


class ToolRulesMiddleware(AgentMiddleware[SalonState, Any]):
    """Deterministic code rules for all Orchestrator control-tool calls."""

    def __init__(self, holder: SnapshotHolder | None = None) -> None:
        super().__init__()
        self.holder = holder
        self._cancel_gates: dict[frozenset[str], dict[str, Any]] = {}

    def _violation(self, request: ToolCallRequest) -> tuple[str, str | None] | None:
        name = request.tool_call["name"]
        args = request.tool_call["args"]
        state = request.state
        messages = state.get("messages", [])
        context = request.runtime.context

        if state.get("verify_retries", 0) >= 1:
            if not (
                name in _PROPOSE_TOOLS
                and allow_propose_on_retry(messages, turn_id=context.turn_id, codes=hint_codes(messages))
            ):
                return ("rewrite_tool_forbidden", None)

        if _bad_args(request):
            return ("bad_args", None)

        agent = _TASK_AGENTS.get(name)
        if agent:
            req_text = args["request"]
            if not req_text.strip():
                return ("bad_args", None)
            if has_machine_timestamp(req_text):
                return ("bad_args", _ISO_REQUEST_HINT)

            failures = sum(
                isinstance(message, ToolMessage)
                and message.name == name
                and message.status == "error"
                and isinstance(message.artifact, dict)
                and message.artifact.get("turn_id") == context.turn_id
                for message in messages
            )
            if failures >= 2:
                return ("retry_exhausted", None)

        return None

    def _refused(self, request: ToolCallRequest, code: str, *, hint: str | None = None) -> ToolMessage:
        context = request.runtime.context
        logger.info(
            "tool_call_refused",
            extra={
                "user_id": context.user_id,
                "turn_id": context.turn_id,
                "thread_id": context.thread_id,
                "tool": request.tool_call["name"],
                "error_code": code,
            },
        )
        return _refuse(request, code, hint=hint)

    async def awrap_tool_call(self, request: ToolCallRequest, handler: Handler) -> ToolMessage | Command:
        name = request.tool_call["name"]
        cid = request.tool_call["id"]
        if request.tool is None or name not in CONTROL_TOOLS:
            return await handler(request)

        gate: dict[str, Any] | None = None
        if name in _PROPOSE_TOOLS:
            ctx = request.runtime.context if request.runtime is not None else None
            gates = getattr(ctx, "cancel_gates", None)
            if not isinstance(gates, dict):
                gates = self._cancel_gates
            ai_calls = None
            for m in reversed(request.state.get("messages", [])):
                if isinstance(m, AIMessage) and any(c.get("id") == cid for c in (m.tool_calls or [])):
                    ai_calls = m.tool_calls
                    break
            if ai_calls:
                cancels = [c["id"] for c in ai_calls if c["name"] == "propose_cancel"]
                if cancels:
                    key = frozenset(c["id"] for c in ai_calls if c.get("id"))
                    if key:
                        gate = gates.setdefault(
                            key,
                            {"remaining": len(cancels), "event": asyncio.Event()},
                        )

        if gate is not None and name == "propose_cancel":
            try:
                viol = self._violation(request)
                if viol is None:
                    return await handler(request)
                return self._refused(request, viol[0], hint=viol[1])
            finally:
                gate["remaining"] -= 1
                if gate["remaining"] <= 0:
                    gate["event"].set()

        if gate is not None and name in {"propose_book", "propose_move"}:
            try:
                await asyncio.wait_for(gate["event"].wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass

        viol = self._violation(request)
        if viol is None:
            return await handler(request)
        return self._refused(request, viol[0], hint=viol[1])
