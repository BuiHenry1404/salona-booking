"""Azure content-filter middleware for the receptionist loop (Spec v1.14 §3.3.3)."""
from __future__ import annotations

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelRequest,
    ModelResponse,
    hook_config,
)
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.runtime import Runtime
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.salon.orchestrator.state import SalonContext, SalonState
from app.agents.salon.orchestrator.verify import (
    code_fallback_reply,
    emit_custom_event,
)
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.subagents.dispatch import (
    ContentFilterInfo,
    extract_content_filter_info,
    is_content_filter,
)
from app.core.logging import get_logger

logger = get_logger(__name__)


def _log_model_filtered(info: ContentFilterInfo) -> None:
    """Emit the privacy-safe 5-key model_filtered warning for the orchestrator."""
    logger.warning(
        "model_filtered",
        extra={
            "category": "content_filter",
            "model": "orchestrator",
            "stage": info.stage,
            "triggers": list(info.triggers),
            "retried": False,
        },
    )


class ContentFilterMiddleware(AgentMiddleware[SalonState, SalonContext]):
    def __init__(self, db: AsyncIOMotorDatabase, holder: SnapshotHolder | None = None) -> None:
        self.db = db
        self.holder = holder

    async def _fallback_end(self, state: SalonState, runtime: Runtime[SalonContext], *, replace_id: str | None = None) -> dict:
        active_holder = runtime.context.holder or self.holder
        await emit_custom_event("salon_stream_reset", {})
        text = await code_fallback_reply(self.db, active_holder, state, runtime.context)
        msg_id = replace_id or f"reply-{runtime.context.turn_id}"
        return {
            "messages": [AIMessage(content=text, id=msg_id, additional_kwargs={"salon_source": "code"})],
            "jump_to": "end",
        }

    @hook_config(can_jump_to=["end"])
    async def abefore_model(self, state: SalonState, runtime: Runtime[SalonContext]) -> dict | None:
        turn_id = runtime.context.turn_id
        for msg in reversed(state["messages"]):
            if not isinstance(msg, ToolMessage):
                break
            art = msg.artifact if isinstance(msg.artifact, dict) else {}
            if msg.status == "error" and art.get("turn_id") == turn_id and art.get("error") == "content_filter":
                return await self._fallback_end(state, runtime)
        return None

    async def awrap_model_call(self, request: ModelRequest, handler) -> ModelResponse:
        try:
            response = await handler(request)
        except Exception as exc:
            if not is_content_filter(exc):
                raise
            _log_model_filtered(extract_content_filter_info(exc))
            return ModelResponse(result=[AIMessage(content="", response_metadata={"finish_reason": "content_filter"})])
        for msg in getattr(response, "result", ()):
            if isinstance(msg, AIMessage) and msg.response_metadata.get("finish_reason") == "content_filter":
                _log_model_filtered(extract_content_filter_info(response_metadata=msg.response_metadata))
                return ModelResponse(result=[AIMessage(content="", response_metadata={"finish_reason": "content_filter"})])
        return response

    @hook_config(can_jump_to=["end"])
    async def aafter_model(self, state: SalonState, runtime: Runtime[SalonContext]) -> dict | None:
        last = state["messages"][-1] if state.get("messages") else None
        if isinstance(last, AIMessage) and last.response_metadata.get("finish_reason") == "content_filter":
            return await self._fallback_end(state, runtime, replace_id=last.id)
        return None
