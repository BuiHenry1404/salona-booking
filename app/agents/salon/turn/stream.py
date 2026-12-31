"""Stream LangGraph orchestrator tokens, status transitions, resets, and tool events under a per-turn deadline."""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain.agents.middleware.tool_call_limit import ToolCallLimitExceededError

from app.agents.salon.orchestrator import graph as graph_module
from app.agents.salon.orchestrator.middleware.budget import LlmBudgetExceeded
from app.agents.salon.orchestrator.state import SalonContext
from app.agents.salon.turn.events import (
    POST_TOOL_STATUS_LABEL,
    AgentEvent,
    chunk_has_tool_calls,
    extract_chunk_text,
    tool_event,
)
from app.agents.salon.turn.types import TurnHandle
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

LIMIT_ERRORS = (ModelCallLimitExceededError, ToolCallLimitExceededError)


async def stream_graph_events(
    turn: TurnHandle,
    graph_input,
    context: SalonContext,
) -> AsyncIterator[AgentEvent]:
    """Drive `turn.agent.astream_events` with a typed-turn timeout and emit streaming/tool events."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settings.orch_orchestrate_timeout_seconds if turn.kind == "typed" else None
    stream = turn.agent.astream_events(
        graph_input, config=turn.config, context=context, version="v2",
        durability=graph_module.CHECKPOINT_DURABILITY,
    )
    emitted_tokens = False
    had_tool = False
    try:
        while True:
            try:
                async with asyncio.timeout_at(deadline):
                    raw = await anext(stream)
            except StopAsyncIteration:
                return
            kind = raw.get("event")
            tags = raw.get("tags") or ()
            if kind == "on_tool_start":
                if emitted_tokens:
                    yield AgentEvent("stream_reset", {})
                    emitted_tokens = False
                had_tool = True
                event = tool_event(raw)
                if event is not None:
                    yield event
            elif kind in ("on_tool_end", "on_tool_error"):
                event = tool_event(raw)
                if event is not None:
                    yield event
            elif kind == "on_chat_model_start" and "orchestrate" in tags:
                if emitted_tokens:
                    yield AgentEvent("stream_reset", {})
                    emitted_tokens = False
                if had_tool:
                    yield AgentEvent("status", {"label": POST_TOOL_STATUS_LABEL})
            elif kind == "on_chat_model_stream" and "orchestrate" in tags:
                chunk = (raw.get("data") or {}).get("chunk")
                if chunk_has_tool_calls(chunk):
                    if emitted_tokens:
                        yield AgentEvent("stream_reset", {})
                        emitted_tokens = False
                    continue
                delta = extract_chunk_text(chunk)
                if not delta:
                    continue
                if not emitted_tokens and not delta.strip():
                    continue
                emitted_tokens = True
                yield AgentEvent("token", {"text": delta})
            elif kind == "on_custom_event":
                name = raw.get("name")
                if name == "salon_stream_reset":
                    if emitted_tokens:
                        emitted_tokens = False
                        yield AgentEvent("stream_reset", {})
                elif name == "salon_token":
                    text = (raw.get("data") or {}).get("text")
                    if isinstance(text, str) and text:
                        emitted_tokens = True
                        yield AgentEvent("token", {"text": text})
    finally:
        with contextlib.suppress(Exception):
            await stream.aclose()


def log_turn_failure(turn: TurnHandle, exc: Exception) -> None:
    extra = {**turn.ids, "error_type": type(exc).__name__}
    if isinstance(exc, TimeoutError):
        logger.warning(
            "orchestrator_timeout",
            extra={**extra, "seconds": settings.orch_orchestrate_timeout_seconds},
        )
    elif isinstance(exc, (*LIMIT_ERRORS, LlmBudgetExceeded)):
        logger.warning("orchestrator_limit", extra=extra)
    else:
        logger.error("orchestrator_failed", extra=extra, exc_info=True)
