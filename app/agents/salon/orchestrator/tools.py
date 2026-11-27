"""Request-only domain adapters and deterministic receptionist control tools."""
from __future__ import annotations

import json
from datetime import date, datetime
from typing import Annotated

from langchain.tools import ToolRuntime, tool
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from langgraph.types import Command
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import Field

from app.agents.salon.orchestrator.decide import (
    Aside,
    Change,
    DecideLabel,
    decide_and_advance,
    veto,
)
from app.agents.salon.orchestrator.middleware.budget import BudgetMiddleware
from app.agents.salon.orchestrator.state import SalonContext, SalonState
from app.agents.salon.shared.context import SnapshotHolder, TurnSnapshot
from app.agents.salon.shared.schemas import DecisionFact, PendingOutcome

# `CONTROL_TOOLS` sống ở `shared/` (guard cần nó mà không được import
# `orchestrator/`); re-export ở đây cho code/test cũ đọc nó từ tools.
from app.agents.salon.shared.tool_names import CONTROL_TOOLS  # noqa: F401
from app.agents.salon.subagents.appointment.agent import APPOINTMENT
from app.agents.salon.subagents.dispatch import run_subagent
from app.agents.salon.subagents.service.agent import SERVICE
from app.agents.salon.subagents.shop_info.agent import SHOP_INFO
from app.agents.salon.turn.ledger import TurnLedger
from app.core.logging import get_logger
from app.models.user import SelfAddress, User
from app.repositories.user import UserRepository

logger = get_logger(__name__)

_REQUEST_DESCRIPTION = (
    "Short English instruction for the agent: what the customer wants done. Never put ids, "
    "ISO times or computed dates here; the agent reads times itself."
)


def protected_moments(snapshot: TurnSnapshot, intent: dict | None = None) -> list[datetime]:
    """Giờ đang GIỮ cho yêu cầu kế (`memory.next_requests` của phiên Đặt lịch,
    spec §5.1): khách nhắc lại các giờ này khi đồng ý đề xuất đầu không phải
    là đổi ý — `veto` không được hạ `approve` thành `change` vì chúng."""
    if intent:
        return [datetime.fromisoformat(item["held"]["iso"]) for item in intent["next_requests"] if item["held"]]
    session = snapshot.sessions.get("appointment")
    if session is None:
        return []
    return [datetime.fromisoformat(item["iso"]) for item in session.memory.get("next_requests", [])]


def _error(runtime: ToolRuntime[SalonContext, SalonState], code: str, hint: str) -> ToolMessage:
    return ToolMessage(content=json.dumps({"error_code": code, "hint": hint}),
                       name="decide_pending", tool_call_id=runtime.tool_call_id, status="error")


def make_orchestrator_tools(
    db: AsyncIOMotorDatabase, user: User, holder: SnapshotHolder,
) -> list[BaseTool]:
    """Tool của Orchestrator cho MỘT lượt. Chỉ phần thân tool đóng gói theo
    lượt (`db`, `user`, `holder`); schema không phụ thuộc lượt nào."""

    def _budget() -> list[BudgetMiddleware]:
        # Lời gọi model của agent con cũng tính vào `orch_llm_calls_per_user_per_hour`
        # (spec §3.3); `run_subagent` đặt nó trong cùng, dưới retry.
        return [BudgetMiddleware(db, str(user.id))]

    @tool
    async def appointment_task(
        request: Annotated[str, Field(description=_REQUEST_DESCRIPTION)],
        runtime: ToolRuntime[SalonContext, SalonState],
    ) -> ToolMessage:
        """Read appointments or availability, resolve a move/cancel target, or validate a slot. Begin the request with HOLD exact requested slot for explicit booking or change. For an inquiry request check availability only."""
        known_day = None
        intent = runtime.state.get("booking_intent")
        if (intent and intent["kind"] in {"book", "move"} and intent["day"]
                and runtime.context.asked_at < datetime.fromisoformat(intent["expires_at"])):
            known_day = date.fromisoformat(intent["day"]["iso"])
        return await run_subagent(APPOINTMENT, request=request, runtime=runtime,
                                  db=db, user=user, middleware=_budget(), known_day=known_day)

    @tool
    async def shop_info_task(
        request: Annotated[str, Field(description=_REQUEST_DESCRIPTION)],
        runtime: ToolRuntime[SalonContext, SalonState],
    ) -> ToolMessage:
        """Read shop opening hours, closed days or current status."""
        return await run_subagent(SHOP_INFO, request=request, runtime=runtime,
                                  db=db, user=user, middleware=_budget())

    @tool
    async def service_task(
        request: Annotated[str, Field(description=_REQUEST_DESCRIPTION)],
        runtime: ToolRuntime[SalonContext, SalonState],
    ) -> ToolMessage:
        """Look up catalog services, prices and durations."""
        return await run_subagent(SERVICE, request=request, runtime=runtime,
                                  db=db, user=user, middleware=_budget())

    @tool
    async def decide_pending(
        label: Annotated[DecideLabel, Field(
            description="What the customer's message means for the pending proposal: approve "
                        "(agrees), reject (declines), change (wants another time or service), unclear "
                        "(cannot tell), none (talks about something else).")],
        aside: Annotated[Aside | None, Field(
            description="relative_free: agrees only 'if free' / relative to something; "
                        "defer_only: wants to decide later; defer_with_request: decide later "
                        "and asks something else. null otherwise.")],
        change: Annotated[Change | None, Field(
            description="For change, specify time, service, or both. Otherwise null.")],
        reason: Annotated[str, Field(description="One short English sentence: why this label.")],
        runtime: ToolRuntime[SalonContext, SalonState],
    ) -> Command | ToolMessage:
        """Record the customer's decision on the pending proposal. Call it once per turn,
        when the customer answers a pending proposal. Inquiries can proceed independently."""
        context: SalonContext = runtime.context
        snapshot = await holder.current()
        pending = snapshot.pending
        if pending is None:
            # Lưới an toàn — `ToolRulesMiddleware` đã chặn trường hợp này (`no_pending`).
            return _error(runtime, "no_pending", "There is no pending proposal to decide.")

        checked = veto(label, aside, context.question, pending, context.asked_at,
                       protected=protected_moments(snapshot, runtime.state.get("booking_intent")), change=change)
        if checked.reject_code is not None:
            return _error(runtime, checked.reject_code,
                          "The customer only repeated the proposed time; that is not a change. "
                          "Choose another label.")

        patch = await decide_and_advance(
            runtime.state, db=db, user=user, proposal_id=pending.id, label=checked.label,
            change=change if label == "change" else None,
            holder=holder, turn_id=context.turn_id, asked_at=context.asked_at,
            ledger=TurnLedger(db), thread_id=context.thread_id,
        )
        if "pending_outcome" not in patch:
            detail = patch.get("booking_control_result") or patch["booking_commit_result"]
            message = _error(runtime, detail.get("code", detail["status"]), "Recheck the pending proposal.")
            return Command(update={**patch, "messages": [message]})
        outcome = PendingOutcome.model_validate(patch["pending_outcome"])
        logger.info("pending_decided", extra={
            "user_id": str(user.id), "turn_id": context.turn_id, "thread_id": context.thread_id,
            "label": label, "applied_label": checked.label, "veto_reason": checked.reason,
            "outcome": outcome.outcome,
        })

        fact = DecisionFact(outcome=outcome.outcome, proposal_kind=outcome.kind, at=outcome.at,
                            error=outcome.error)
        summary = {
            "outcome": outcome.outcome,
            "applied_label": checked.label,
            "veto_reason": checked.reason,
            "proposal_kind": outcome.kind,
            "at": outcome.at.spoken,
            "error": outcome.error,
            "nearest_free": [moment.spoken for moment in outcome.nearest],
        }
        return Command(update={
            "messages": [ToolMessage(content=json.dumps(summary, ensure_ascii=False),
                                     name="decide_pending", tool_call_id=runtime.tool_call_id)],
            "pending_decided": True,
            **patch,
            "decide_calls": runtime.state.get("decide_calls", 0) + 1,
            "turn_facts": [fact.model_dump(mode="json")],
        })

    @tool
    async def remember_address(
        form: Annotated[SelfAddress, Field(
            description="How the customer said they want to be addressed.")],
        runtime: ToolRuntime[SalonContext, SalonState],
    ) -> Command:
        """Record how the customer wants to be addressed. Call it only when the customer
        says this themselves (for example they call themselves aunt when booking, or say
        "just call me uncle") — never guess it from their name or writing style. Call it
        again if they later ask to be addressed differently."""
        # Ghi vào DB (memory, sống qua mọi cuộc trò chuyện) VÀ lên chính `User`
        # object `holder` đang giữ — `load_snapshot` không đọc lại user (chỉ
        # nhận nó qua tham số), nên không sửa object này thì `mark_stale()`
        # vẫn dựng lại bối cảnh với `self_address` cũ.
        await UserRepository(db).set_self_address(str(user.id), form)
        user.self_address = form
        holder.mark_stale()
        return Command(update={
            "messages": [ToolMessage(content=json.dumps({"ok": True}),
                                     name="remember_address", tool_call_id=runtime.tool_call_id)],
        })

    return [appointment_task, shop_info_task, service_task, decide_pending, remember_address]
