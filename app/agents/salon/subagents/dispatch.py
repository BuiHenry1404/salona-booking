"""Stateless domain agent invocation and raw tool evidence."""
from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Callable, Literal

import httpx
import openai
from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
)
from langchain.agents.structured_output import StructuredOutputError, ToolStrategy
from langchain.tools import ToolRuntime
from langchain_core.exceptions import ModelError
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field, model_validator

from app.agents.llm import build_chat_model
from app.agents.salon.shared.context import (
    UNTRUSTED_LABEL,
    TurnSnapshot,
    render_context,
)
from app.agents.salon.shared.schemas import AgentName, QuestionField
from app.core.clock import to_local
from app.core.config import settings
from app.core.logging import get_logger
from app.models.user import User

logger = get_logger(__name__)

# Thử lại MỘT lần gọi model khi lỗi tạm thời (khác tầng: không chạy lại cả agent).
MODEL_RETRIES = 1
MODEL_RETRY_DELAY_SECONDS = 0.5

ErrorCode = Literal["timeout", "model_error", "schema_invalid", "content_filter"]


class SubagentResult(BaseModel):
    """Model summary and follow-up question, presented alongside domain tool results."""

    summary: str = Field(default="", description="Short summary for the receptionist.")
    status: Literal["ok", "need_info", "failed"] = Field(
        description="ok: task done. need_info: one piece must be asked from the customer. "
                    "failed: the task cannot be done.")
    question_fields: list[QuestionField] = Field(
        description="With need_info: every piece to ask for, all at once.")
    question_text: str | None = Field(
        description="With need_info: a short note for the Orchestrator (English) saying what "
                    "to ask; mention only times taken from tool results.")
    error_code: str | None = Field(
        description="With failed: the tool error code, copied as written.")

    @model_validator(mode="after")
    def _need_info_names_its_question(self) -> SubagentResult:
        if self.status == "need_info" and (not self.question_fields or not self.question_text):
            raise ValueError("need_info requires question_fields and question_text")
        return self


AppointmentAction = Literal[
    "check_availability",
    "validate_book",
    "validate_move",
    "resolve_cancel",
    "list_appointments",
]
ServicePurpose = Literal["catalog", "cancel_target", "move_target"]
OperationId = Literal["op1", "op2", "op3"]


@dataclass
class RunContext:
    db: AsyncIOMotorDatabase
    user: User
    request: str
    question: str = ""
    domain: AgentName | None = None
    action: AppointmentAction | None = None
    purpose: ServicePurpose | None = None
    operation_id: OperationId = "op1"
    reference_datetime: datetime | None = None
    timezone: str = "Asia/Ho_Chi_Minh"
    known_day: date | None = None
    allow_context_date: bool = False
    today: date | None = None


@dataclass
class SubagentSpec:
    name: AgentName
    prompt: str
    build_tools: Callable[[RunContext], list[BaseTool] | Awaitable[list[BaseTool]]]


def is_content_filter(exc: BaseException) -> bool:
    if isinstance(exc, openai.ContentFilterFinishReasonError):
        return True
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error", body)
        if isinstance(error, dict) and error.get("code") == "content_filter":
            return True
    return getattr(exc, "code", None) == "content_filter" or (
        isinstance(exc, ValueError) and str(exc) ==
        "Azure has not provided the response due to a content filter being triggered"
    )


def is_transient(exc: BaseException) -> bool:
    """Lỗi TẠM THỜI — thử lại có thể khác: timeout, mất kết nối, 429, 5xx.
    400/401/403/404 và lỗi lập trình thì thử lại vẫn vậy."""
    if is_content_filter(exc):
        return False
    if isinstance(exc, ModelError):
        return exc.is_retryable
    if isinstance(exc, (openai.APIConnectionError, httpx.TimeoutException,
                        httpx.TransportError, asyncio.TimeoutError)):
        return True
    if isinstance(exc, openai.APIStatusError):
        return exc.status_code == 429 or exc.status_code >= 500
    return False


async def tools_for(spec: SubagentSpec, ctx: RunContext) -> list[BaseTool]:
    """Tool của agent con cho MỘT lần gọi — `build_tools` đồng bộ hay async đều được."""
    tools = spec.build_tools(ctx)
    if inspect.isawaitable(tools):
        tools = await tools
    return list(tools)


def _build_agent(spec: SubagentSpec, tools: list[BaseTool], middleware: Sequence[AgentMiddleware]):
    return create_agent(
        model=build_chat_model(tags=[spec.name], streaming=False, max_retries=0),
        tools=tools,
        system_prompt=spec.prompt,
        middleware=[
            # Đếm lời gọi MODEL (≤ 4 vòng tool + lời gọi kết quả cuối) — không
            # dùng ToolCallLimitMiddleware: nó đếm cả tool call của
            # ToolStrategy nên agent dùng đủ 4 tool sẽ bị coi là lỗi.
            ModelCallLimitMiddleware(run_limit=settings.salon_subagent_max_rounds + 1,
                                     exit_behavior="error"),
            # `on_failure="error"`: mặc định "continue" trả một AIMessage tiếng
            # Anh chứa lỗi thay vì ném ra.
            ModelRetryMiddleware(max_retries=MODEL_RETRIES, retry_on=is_transient,
                                 on_failure="error", initial_delay=MODEL_RETRY_DELAY_SECONDS),
            # BudgetMiddleware (Task 13) vào đây — trong cùng, để mỗi lần thử
            # lại cũng được đếm vào `orch_llm_calls_per_user_per_hour`.
            *middleware,
        ],
        context_schema=RunContext,
        response_format=ToolStrategy(SubagentResult),
        name=spec.name,
        checkpointer=False,
    )


async def _invoke(make_agent: Callable[[], Awaitable[Any]], message: HumanMessage, *,
                  timeout: float, log_extra: dict, context: RunContext,
                  ) -> tuple[SubagentResult | None, list[BaseMessage], ErrorCode | None]:
    """Keep completed tool results if the model times out before its final summary."""
    latest: dict = {"messages": [message]}

    async def _drive() -> None:
        agent = await make_agent()
        async for state in agent.astream({"messages": [message]}, stream_mode="values", context=context):
            if any(isinstance(m, AIMessage) and m.response_metadata.get("finish_reason") == "content_filter"
                   for m in state["messages"]):
                raise openai.ContentFilterFinishReasonError()
            latest.update(state)

    error: ErrorCode | None = None
    try:
        await asyncio.wait_for(_drive(), timeout)
    except asyncio.TimeoutError:
        error = "timeout"
        logger.warning("subagent_timeout", extra={**log_extra, "timeout_seconds": timeout})
    except StructuredOutputError as exc:
        error = "schema_invalid"
        logger.warning("subagent_schema_invalid",
                       extra={**log_extra, "error_type": type(exc).__name__})
    except Exception as exc:
        # Lỗi model (đã hết lượt thử lại), chạm trần lời gọi model
        # (`ModelCallLimitExceededError`), lỗi tool ngoài dự kiến, lỗi DB lúc dựng tool.
        error = "model_error"
        # Có traceback để soi lỗi lập trình trong tool; không có chữ khách.
        if is_content_filter(exc):
            error = "content_filter"
            logger.warning("model_filtered", extra={"category": "content_filter", "model": log_extra["agent"]})
        else:
            logger.exception("subagent_error", extra={**log_extra, "error_type": type(exc).__name__})
    output = latest.get("structured_response")
    if error is None and not isinstance(output, SubagentResult):
        error = "schema_invalid"
    return (None if error else output), list(latest["messages"]), error


def _context_block(
    spec: SubagentSpec,
    snapshot: TurnSnapshot | None,
    *,
    asked_at: datetime,
    reference_datetime: datetime,
) -> str:
    if snapshot is not None:
        rendered = render_context(
            snapshot,
            audience=spec.name,
            turn_facts=[],
            memory_text=None,
            now=asked_at,
        ).replace("<", "").replace(">", "")
    else:
        rendered = (
            f"Today: {reference_datetime.date().isoformat()} "
            f"{reference_datetime.strftime('%H:%M')}"
        )
    return f"<context>\n{rendered}\n</context>"


async def run_subagent(
    spec: SubagentSpec,
    *,
    request: str,
    runtime: ToolRuntime,
    db: AsyncIOMotorDatabase,
    user: User,
    middleware: Sequence[AgentMiddleware] = (),
    action: AppointmentAction | None = None,
    purpose: ServicePurpose | None = None,
    operation_id: OperationId = "op1",
    known_day: date | None = None,
    snapshot: TurnSnapshot | None = None,
    active_intent: dict | None = None,
) -> ToolMessage:
    context = runtime.context
    reference_datetime = to_local(context.asked_at)
    ctx = RunContext(
        db=db,
        user=user,
        request=request,
        question=context.question,
        domain=spec.name,
        action=action,
        purpose=purpose,
        operation_id=operation_id,
        reference_datetime=reference_datetime,
        timezone="Asia/Ho_Chi_Minh",
        known_day=known_day,
        allow_context_date=(spec.name == "appointment" and known_day is not None),
        today=reference_datetime.date(),
    )
    allowed: set[str] = set()

    async def make_agent():
        tools = await tools_for(spec, ctx)
        allowed.update(t.name for t in tools)
        return _build_agent(spec, tools, middleware)

    parts: list[str] = []
    if spec.name in {"appointment", "shop_info"}:
        parts.append(_context_block(
            spec, snapshot, asked_at=context.asked_at, reference_datetime=reference_datetime,
        ))
    if spec.name == "appointment" and (active_intent is not None or known_day is not None):
        booking_ctx: dict[str, Any] = {}
        if known_day is not None:
            booking_ctx["known_day"] = known_day.isoformat()
        if active_intent is not None:
            booking_ctx["active_intent"] = active_intent
        parts.append(f"Active booking context: {json.dumps(booking_ctx, ensure_ascii=False)}")
    if action is not None:
        parts.append(f"Action: {action}")
    parts.append(f"Orchestrator request: {request}")
    parts.extend([UNTRUSTED_LABEL, context.question])

    result, messages, error = await _invoke(
        make_agent, HumanMessage("\n".join(parts)), timeout=settings.orch_task_timeout_seconds,
        context=ctx, log_extra={"agent": spec.name, "turn_id": context.turn_id})
    results = []
    errors = []
    for message in messages:
        if not isinstance(message, ToolMessage) or message.name not in allowed:
            continue
        if message.status != "success":
            continue
        data = json.loads(message.content)
        if data.get("error"):
            errors.append(data)
            if message.name == "hold_slot":
                availability = data.get("availability")
                if isinstance(availability, dict) and not availability.get("error"):
                    results.append({"source_tool": "find_free_slots", "result": availability})
            continue
        results.append({"source_tool": message.name, "result": data})

    artifact: dict[str, Any] = {
        "turn_id": context.turn_id,
        "domain": spec.name,
        "action": action,
        "purpose": purpose,
        "operation_id": operation_id,
        "results": results,
    }
    if error is not None:
        artifact["error"] = error
    summary = result.model_dump() if result else {"status": "failed", "error_code": error}
    content = {
        **summary,
        "agent": spec.name,
        "action": action,
        "purpose": purpose,
        "operation_id": operation_id,
        "results": results,
        "errors": errors,
    }
    return ToolMessage(
        content=json.dumps(content, ensure_ascii=False),
        artifact=artifact,
        name=f"{spec.name}_task",
        tool_call_id=runtime.tool_call_id,
        status="error" if error is not None else "success",
    )
