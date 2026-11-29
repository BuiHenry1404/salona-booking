"""Stateless domain agent invocation and raw tool evidence."""
from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Callable, Literal
from uuid import uuid4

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
from app.agents.salon.shared.context import UNTRUSTED_LABEL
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


def _items(domain: str, tool: str, data: dict):
    if domain == "service":
        services = [data["service"]] if tool == "get_service" else data.get("services", [])
        for service in services:
            yield "svc", {**service, "service_id": service["id"]}
    elif domain == "appointment":
        if tool == "parse_time":
            day = data.get("day") or (data.get("iso") or "")[:10]
            if day and not {"time_passed", "too_far", "week"}.intersection(data.get("missing", [])):
                parsed = date.fromisoformat(day)
                yield "day", {"iso": day, "spoken": f"ngày {parsed.day}/{parsed.month}"}
        elif tool == "hold_slot" and "held" in data:
            yield "hold", data["held"]
        elif tool == "resolve_target" and data.get("target"):
            yield "tgt", data["target"]


async def run_subagent(spec: SubagentSpec, *, request: str, runtime: ToolRuntime,
                       db: AsyncIOMotorDatabase, user: User,
                       middleware: Sequence[AgentMiddleware] = (),
                       known_day: date | None = None) -> ToolMessage:
    context = runtime.context
    ctx = RunContext(db=db, user=user, request=request, question=context.question,
                     known_day=known_day, today=to_local(context.asked_at).date())
    allowed = set()

    async def make_agent():
        tools = await tools_for(spec, ctx)
        allowed.update(t.name for t in tools)
        return _build_agent(spec, tools, middleware)

    parts = [request]
    if spec.name in {"appointment", "shop_info"}:
        parts.append(f"Salon date: {to_local(context.asked_at).date().isoformat()}")
    if known_day:
        parts.append(f"Current booking day: {known_day.isoformat()}")
    parts.extend([UNTRUSTED_LABEL, context.question])
    result, messages, error = await _invoke(
        make_agent, HumanMessage("\n".join(parts)), timeout=settings.orch_task_timeout_seconds,
        context=ctx, log_extra={"agent": spec.name, "turn_id": context.turn_id})
    evidence = {}
    results = []
    errors = []
    held_times = set()
    invocation = uuid4().hex[:8]
    for message in messages:
        if not isinstance(message, ToolMessage) or message.name not in allowed:
            continue
        if message.status != "success":
            continue
        data = json.loads(message.content)
        if data.get("error"):
            errors.append(data)
            continue
        results.append({"source_tool": message.name, "result": data})
        for family, item in _items(spec.name, message.name, data):
            if family == "hold":
                if item["iso"] in held_times:
                    continue
                held_times.add(item["iso"])
            ref = f"{family}_{invocation}_{len(evidence) + 1}"
            evidence[ref] = {"turn_id": context.turn_id, "domain": spec.name,
                             "source_tool": message.name, "item": item}
    artifact = {"turn_id": context.turn_id, "domain": spec.name,
                "results": results, "evidence": evidence}
    if error == "content_filter":
        artifact["error"] = error
    summary = result.model_dump() if result else {"status": "failed", "error_code": error}
    content = {**summary, "agent": spec.name, "results": results, "errors": errors,
               "evidence": {ref: record["item"] for ref, record in evidence.items()}}
    return ToolMessage(content=json.dumps(content, ensure_ascii=False), artifact=artifact,
                       name=f"{spec.name}_task", tool_call_id=runtime.tool_call_id,
                       status="error" if summary["status"] == "failed" else "success")
