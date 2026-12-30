"""Stateless domain agent invocation and raw tool evidence."""
from __future__ import annotations

import asyncio
import inspect
import json
import time
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Callable, Literal, TypeVar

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
from app.agents.salon.shared.artifacts import grounded_service_rows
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

AZURE_CONTENT_FILTER_VALUE_ERROR = (
    "Azure has not provided the response due to a content filter being triggered"
)
HARM_FILTER_CATEGORIES = frozenset({"hate", "sexual", "violence", "self_harm"})
KNOWN_FILTER_CATEGORIES = frozenset({
    "hate",
    "sexual",
    "violence",
    "self_harm",
    "jailbreak",
    "indirect_attack",
    "protected_material_text",
    "protected_material_code",
    "profanity",
    "custom_blocklists",
    "defender_for_ai",
})
BENIGN_PROMPT_TRIGGERS = frozenset({"jailbreak", "indirect_attack"})
BENIGN_COMPLETION_TRIGGERS = frozenset({"protected_material_text", "protected_material_code"})
READ_ONLY_RETRY_AGENTS = frozenset({"service", "shop_info"})
MIN_RETRY_REMAINING_SECONDS = 2.0
_FIELD_MAP: dict[str, QuestionField] = {
    "day": "day",
    "week": "day",
    "time": "time",
    "part_of_day": "time",
}
_APPT_CONFLICT_STATUSES = frozenset({"off_grid", "taken", "closed_day", "outside_hours"})

_ExcT = TypeVar("_ExcT", bound=BaseException)


@dataclass(frozen=True)
class ContentFilterInfo:
    stage: Literal["prompt", "completion", "unknown"]
    triggers: tuple[str, ...]
    harm: bool
    has_results: bool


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


@dataclass
class RunContext:
    db: AsyncIOMotorDatabase
    user: User
    request: str
    question: str = ""
    domain: AgentName | None = None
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
        isinstance(exc, ValueError) and str(exc) == AZURE_CONTENT_FILTER_VALUE_ERROR
    )


def attach_filter_metadata(exc: _ExcT, response_metadata: dict | None) -> _ExcT:
    if isinstance(response_metadata, dict):
        exc._salon_response_metadata = response_metadata  # type: ignore[attr-defined]
    return exc


def _is_entry_triggered(detail: dict[str, Any]) -> bool:
    return detail.get("filtered") is True or (
        detail.get("filtered") is None and detail.get("detected") is True
    )


def _extract_triggered_categories(mapping: Any) -> tuple[tuple[str, ...], bool]:
    if not isinstance(mapping, dict) or not mapping:
        return (), False
    triggered: set[str] = set()
    inspected = False
    for key, detail in mapping.items():
        category = key if key in KNOWN_FILTER_CATEGORIES else "other"
        if isinstance(detail, dict):
            inspected = True
            if _is_entry_triggered(detail):
                triggered.add(category)
        elif isinstance(detail, list):
            inspected = True
            for item in detail:
                if not isinstance(item, dict) or _is_entry_triggered(item):
                    triggered.add(category)
    return tuple(sorted(triggered)), inspected


def _extract_results_from_response(exc: BaseException | None) -> Any:
    if not isinstance(exc, openai.ContentFilterFinishReasonError):
        return None
    resp = getattr(exc, "response", None)
    if resp is None or not callable(getattr(resp, "json", None)):
        return None
    try:
        payload = resp.json()
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    choices = payload.get("choices")
    if not isinstance(choices, (list, tuple)):
        return None
    for choice in choices:
        if isinstance(choice, dict) and choice.get("finish_reason") == "content_filter":
            return choice.get("content_filter_results")
    return None


def extract_content_filter_info(
    exc: BaseException | None = None,
    *,
    response_metadata: dict | None = None,
) -> ContentFilterInfo:
    meta = (
        response_metadata
        if isinstance(response_metadata, dict)
        else getattr(exc, "_salon_response_metadata", None)
    )
    is_completion = (
        (isinstance(meta, dict) and meta.get("finish_reason") == "content_filter")
        or isinstance(exc, openai.ContentFilterFinishReasonError)
        or (isinstance(exc, ValueError) and str(exc) == AZURE_CONTENT_FILTER_VALUE_ERROR)
    )
    if is_completion:
        results = meta.get("content_filter_results") if isinstance(meta, dict) else None
        if results is None:
            results = _extract_results_from_response(exc)
        triggers, has_results = _extract_triggered_categories(results)
        return ContentFilterInfo(
            stage="completion",
            triggers=triggers,
            harm=any(cat in HARM_FILTER_CATEGORIES for cat in triggers),
            has_results=has_results,
        )

    body = getattr(exc, "body", None) if exc is not None else None
    if isinstance(body, dict):
        error = body.get("error") if isinstance(body.get("error"), dict) else body
        inner = error.get("innererror") if isinstance(error.get("innererror"), dict) else {}
        raw_results = (
            inner.get("content_filter_result")
            or inner.get("content_filter_results")
            or error.get("content_filter_result")
            or error.get("content_filter_results")
        )
        triggers, has_results = _extract_triggered_categories(raw_results)
        return ContentFilterInfo(
            stage="prompt",
            triggers=triggers,
            harm=any(cat in HARM_FILTER_CATEGORIES for cat in triggers),
            has_results=has_results,
        )

    stage: Literal["prompt", "completion", "unknown"] = (
        "prompt" if isinstance(exc, openai.APIStatusError) else "unknown"
    )
    return ContentFilterInfo(stage=stage, triggers=(), harm=False, has_results=False)


def _retry_mode(
    agent: AgentName,
    info: ContentFilterInfo,
) -> Literal["completion", "jailbreak_stripped"] | None:
    if info.harm or not info.has_results:
        return None
    if info.stage == "completion" and set(info.triggers) <= BENIGN_COMPLETION_TRIGGERS:
        return "completion"
    if (
        agent in READ_ONLY_RETRY_AGENTS
        and info.stage == "prompt"
        and bool(info.triggers)
        and set(info.triggers) <= BENIGN_PROMPT_TRIGGERS
    ):
        return "jailbreak_stripped"
    return None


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


def _build_agent(
    spec: SubagentSpec,
    tools: list[BaseTool],
    middleware: Sequence[AgentMiddleware],
    *,
    reasoning_effort: Literal["none", "low", "medium", "high"] | None = "low",
):
    return create_agent(
        model=build_chat_model(
            tags=[spec.name], streaming=False, max_retries=0, reasoning_effort=reasoning_effort,
        ),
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


async def _invoke(
    make_agent: Callable[[], Awaitable[Any]],
    message: HumanMessage,
    *,
    timeout: float,
    log_extra: dict,
    context: RunContext,
) -> tuple[SubagentResult | None, list[BaseMessage], ErrorCode | None, ContentFilterInfo | None]:
    """Keep completed tool results if the model times out before its final summary."""
    latest: dict = {"messages": [message]}

    async def _drive() -> None:
        agent = await make_agent()
        async for state in agent.astream({"messages": [message]}, stream_mode="values", context=context):
            for m in state["messages"]:
                if isinstance(m, AIMessage) and m.response_metadata.get("finish_reason") == "content_filter":
                    raise attach_filter_metadata(openai.ContentFilterFinishReasonError(), m.response_metadata)
            latest.update(state)

    error: ErrorCode | None = None
    filter_info: ContentFilterInfo | None = None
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
        if is_content_filter(exc):
            error = "content_filter"
            filter_info = extract_content_filter_info(exc)
        else:
            logger.exception("subagent_error", extra={**log_extra, "error_type": type(exc).__name__})
    output = latest.get("structured_response")
    if error is None and not isinstance(output, SubagentResult):
        error = "schema_invalid"
    return (None if error else output), list(latest["messages"]), error, filter_info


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


def _normalize_subagent_output(
    spec_name: AgentName,
    purpose: str | None,
    summary: dict[str, Any],
    results: list[dict[str, Any]],
    error: ErrorCode | None,
) -> dict[str, Any]:
    """Enforce domain-scoped status and question_fields from verified tool results."""
    out = dict(summary)
    if error is not None:
        return out

    if spec_name == "service":
        status = out.get("status")
        filtered: list[QuestionField] = (
            []
            if status == "ok"
            else list(dict.fromkeys(f for f in (out.get("question_fields") or []) if f == "service"))
        )
        out["question_fields"] = filtered
        if status == "need_info" and not filtered:
            valid_entries = [
                (entry.get("source_tool"), entry["result"])
                for entry in results
                if isinstance(entry, dict)
                and isinstance(entry.get("result"), dict)
                and not entry.get("error")
                and not entry.get("stale")
                and entry.get("status", "success") == "success"
                and not entry["result"].get("error")
                and not entry["result"].get("stale")
            ]
            pinned_ids = {
                res["service"]["id"]
                for st, res in valid_entries
                if st == "get_service"
                and isinstance(res.get("service"), dict)
                and res["service"].get("id")
            }
            has_list_services = any(st == "list_services" for st, _ in valid_entries)

            all_resolved = True
            for st, res in valid_entries:
                if st == "search_services":
                    rows = res.get("services") or []
                    is_single_full = (
                        len(rows) == 1
                        and isinstance(rows[0], dict)
                        and bool(rows[0].get("id"))
                        and rows[0].get("match_type", "full") == "full"
                    )
                    is_pinned = any(
                        isinstance(row, dict) and row.get("id") in pinned_ids for row in rows
                    )
                    is_empty_resolved = not rows and has_list_services and bool(pinned_ids)
                    if not (is_single_full or is_pinned or is_empty_resolved):
                        all_resolved = False
                        break
                elif st == "list_services" and not pinned_ids:
                    all_resolved = False
                    break

            if (purpose == "inquiry" and bool(valid_entries)) or (
                grounded_service_rows({"domain": "service", "results": results}) and all_resolved
            ):
                out["status"] = "ok"
                out["question_fields"] = []
                out["question_text"] = None
            else:
                out["status"] = "need_info"
                out["question_fields"] = ["service"]
                out["question_text"] = "Ask which service the customer wants."
        return out

    if spec_name == "appointment" and purpose in {"book", "move"}:
        has_held = False
        last_parse: dict[str, Any] | None = None
        last_asked_status: str | None = None
        for entry in results:
            if not isinstance(entry, dict):
                continue
            res = entry.get("result")
            if not isinstance(res, dict):
                continue
            st = entry.get("source_tool")
            if st == "hold_slot" and isinstance(res.get("held"), dict):
                has_held = True
            elif st == "parse_time" and res.get("purpose") != "target_booking":
                last_parse = res
            elif st == "find_free_slots" and res.get("asked_status"):
                last_asked_status = res["asked_status"]

        has_yours = last_asked_status == "yours"
        if not has_held and not has_yours:
            inferred: list[QuestionField] = []
            if last_parse is not None:
                p_status = last_parse.get("status")
                if p_status in {"incomplete", "ambiguous"}:
                    for raw_field in last_parse.get("missing_fields") or []:
                        mapped = _FIELD_MAP.get(raw_field)
                        if mapped and mapped not in inferred:
                            inferred.append(mapped)
                elif p_status == "needs_confirmation" or (
                    p_status == "invalid" and last_parse.get("reason") == "off_grid"
                ):
                    inferred.append("time")
            if last_asked_status in _APPT_CONFLICT_STATUSES and "time" not in inferred:
                inferred.append("time")
            if inferred:
                merged = list(out.get("question_fields") or []) if out.get("status") == "need_info" else []
                for field in inferred:
                    if field not in merged:
                        merged.append(field)
                out["status"] = "need_info"
                out["question_fields"] = merged
                out["error_code"] = None
                if not (out.get("question_text") or "").strip():
                    out["question_text"] = (
                        out.get("summary") or "Ask the customer to clarify the booking date or time."
                    )
        return out

    if spec_name == "appointment" and purpose == "cancel" and out.get("status") in {"failed", "ok"}:
        # The specialist cannot cancel by design; it sometimes reports that as a failure.
        # An unfiltered lookup returns the only booking even when it is not the one asked for.
        resolved = [
            entry["result"]
            for entry in results
            if isinstance(entry, dict)
            and entry.get("source_tool") == "resolve_target"
            and isinstance(entry.get("result"), dict)
        ]
        targets = [res.get("target") for res in resolved]
        if (
            targets
            and all(res.get("applied_filters") for res in resolved)
            and all(isinstance(target, dict) and target.get("appointment_id") for target in targets)
            and len({target["appointment_id"] for target in targets}) == 1
        ):
            out["status"] = "ok"
            # Keep its note: it may say this is not the booking the customer named.
            out["summary"] = (
                f"Found the booking on {targets[-1]['previous_at']['spoken']}; "
                "only the receptionist can propose cancelling it. "
                f"Specialist note: {out.get('summary') or 'none'}"
            )
            out["question_fields"] = []
            out["question_text"] = None
            out["error_code"] = None
        return out

    return out


async def run_subagent(
    spec: SubagentSpec,
    *,
    request: str,
    runtime: ToolRuntime,
    db: AsyncIOMotorDatabase,
    user: User,
    middleware: Sequence[AgentMiddleware] = (),
    known_day: date | None = None,
    snapshot: TurnSnapshot | None = None,
    retime_revision: dict | None = None,
    purpose: str | None = None,
) -> ToolMessage:
    context = runtime.context
    reference_datetime = to_local(context.asked_at)
    ctx = RunContext(
        db=db,
        user=user,
        request=request,
        question=context.question,
        domain=spec.name,
        reference_datetime=reference_datetime,
        timezone="Asia/Ho_Chi_Minh",
        known_day=known_day,
        allow_context_date=(spec.name == "appointment" and known_day is not None),
        today=reference_datetime.date(),
    )
    allowed: set[str] = set()
    cached_tools: list[BaseTool] | None = None

    async def make_agent(reasoning_effort: Literal["none", "low", "medium", "high"] | None = "low"):
        nonlocal cached_tools
        if cached_tools is None:
            cached_tools = await tools_for(spec, ctx)
            allowed.update(t.name for t in cached_tools)
        return _build_agent(spec, cached_tools, middleware, reasoning_effort=reasoning_effort)

    base_parts: list[str] = []
    if spec.name in {"appointment", "shop_info"}:
        base_parts.append(_context_block(
            spec, snapshot, asked_at=context.asked_at, reference_datetime=reference_datetime,
        ))
    if spec.name == "appointment" and retime_revision is not None:
        rev_line = (
            f"Re-time revision (active): kind={retime_revision['kind']}, "
            f"day={retime_revision.get('day_spoken') or retime_revision['day']} ({retime_revision['day']}), "
            f"target_id={retime_revision.get('target_id')}, "
            f"service_ids={retime_revision.get('service_ids', [])}"
        )
        base_parts.append(rev_line)
    if purpose is not None:
        base_parts.append(f"Purpose: {purpose}")
    base_parts.append(f"Orchestrator request: {request}")
    full_parts = (
        list(base_parts)
        if spec.name == "service"
        else [*base_parts, UNTRUSTED_LABEL, context.question]
    )

    started = time.monotonic()
    total_timeout = settings.orch_task_timeout_seconds
    result, messages, error, filter_info = await _invoke(
        lambda: make_agent("low"),
        HumanMessage("\n".join(full_parts)),
        timeout=total_timeout,
        context=ctx,
        log_extra={"agent": spec.name, "turn_id": context.turn_id},
    )

    if error == "content_filter" and filter_info is not None:
        mode = _retry_mode(spec.name, filter_info)
        remaining = total_timeout - (time.monotonic() - started)
        will_retry = mode is not None and remaining >= MIN_RETRY_REMAINING_SECONDS
        logger.warning(
            "model_filtered",
            extra={
                "category": "content_filter",
                "model": spec.name,
                "stage": filter_info.stage,
                "triggers": list(filter_info.triggers),
                "retried": will_retry,
            },
        )
        if will_retry:
            retry_parts = base_parts if mode == "jailbreak_stripped" else full_parts
            result, messages, error, retry_info = await _invoke(
                lambda: make_agent(None),
                HumanMessage("\n".join(retry_parts)),
                timeout=remaining,
                context=ctx,
                log_extra={"agent": spec.name, "turn_id": context.turn_id},
            )
            if error == "content_filter" and retry_info is not None:
                logger.warning(
                    "model_filtered",
                    extra={
                        "category": "content_filter",
                        "model": spec.name,
                        "stage": retry_info.stage,
                        "triggers": list(retry_info.triggers),
                        "retried": False,
                    },
                )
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

    raw_summary = result.model_dump() if result else {"status": "failed", "error_code": error, "question_fields": []}
    summary = _normalize_subagent_output(spec.name, purpose, raw_summary, results, error)
    artifact: dict[str, Any] = {
        "turn_id": context.turn_id,
        "domain": spec.name,
        "subagent_status": summary.get("status"),
        "question_fields": list(summary.get("question_fields") or []),
        "results": results,
    }
    if purpose is not None:
        artifact["purpose"] = purpose
    if error is not None:
        artifact["error"] = error
    content = {
        **summary,
        "agent": spec.name,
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
