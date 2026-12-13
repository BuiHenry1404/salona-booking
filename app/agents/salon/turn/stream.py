"""Stream LangGraph tool events under a per-turn deadline and log turn failures."""
from __future__ import annotations

import asyncio
import contextlib
from typing import AsyncIterator

from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain.agents.middleware.tool_call_limit import ToolCallLimitExceededError

from app.agents.salon.orchestrator.middleware.budget import LlmBudgetExceeded
from app.agents.salon.orchestrator.state import SalonContext
from app.agents.salon.turn.events import AgentEvent, tool_event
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
    """Drive `turn.agent.astream_events` with a typed-turn timeout and emit labelled tool events."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settings.orch_orchestrate_timeout_seconds if turn.kind == "typed" else None
    stream = turn.agent.astream_events(graph_input, config=turn.config, context=context, version="v2")
    try:
        while True:
            try:
                async with asyncio.timeout_at(deadline):
                    raw = await anext(stream)
            except StopAsyncIteration:
                return
            event = tool_event(raw)
            if event is not None:
                yield event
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
