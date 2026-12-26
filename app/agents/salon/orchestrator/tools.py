"""Read-only domain specialist tools, direct propose_* tools, and address control."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import date, datetime
from typing import Annotated, Literal

from langchain.tools import ToolRuntime, tool
from langchain_core.messages import BaseMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.types import Command
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import Field

from app.agents.salon.booking.submit import submit_proposal
from app.agents.salon.orchestrator.middleware.budget import BudgetMiddleware
from app.agents.salon.orchestrator.state import SalonContext, SalonState
from app.agents.salon.shared.artifacts import recent_artifacts
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.shared.tool_names import CONTROL_TOOLS  # noqa: F401
from app.agents.salon.subagents.appointment.agent import APPOINTMENT
from app.agents.salon.subagents.dispatch import run_subagent
from app.agents.salon.subagents.service.agent import SERVICE
from app.agents.salon.subagents.shop_info.agent import SHOP_INFO
from app.core.clock import ensure_aware
from app.core.logging import get_logger
from app.models.user import SelfAddress, User
from app.repositories.user import UserRepository

logger = get_logger(__name__)

AppointmentPurpose = Literal["book", "move", "cancel", "inquiry"]

_REQUEST_DESCRIPTION = (
    "Short English instruction for the agent: what the customer wants done. Never put ids, "
    "ISO times or computed dates here; the agent reads times itself."
)
_APPOINTMENT_REQUEST_DESCRIPTION = (
    "Short English instruction for the agent: what the customer wants done. Include the customer's "
    "own date/time words and exact service wording when targeting an existing booking by service; "
    "never put appointment IDs, ISO times or computed dates here."
)
_SERVICE_REQUEST_DESCRIPTION = (
    "Short English instruction for the agent: what the customer wants done. Keep the customer's "
    "exact service wording rather than translating it; never put service ids, ISO times, or "
    "computed dates here."
)


def resolve_known_day(
    retime_revision: dict | None,
    messages: Sequence[BaseMessage],
    *,
    turn_id: str,
    asked_at: datetime,
) -> date | None:
    if retime_revision and ensure_aware(asked_at) < ensure_aware(datetime.fromisoformat(retime_revision["expires_at"])):
        return date.fromisoformat(retime_revision["day"])
    days: set[str] = set()
    for art in recent_artifacts(messages, turn_id, turns=3):
        if art.get("domain") != "appointment":
            continue
        for entry in art.get("results", []):
            if entry.get("source_tool") == "parse_time":
                res = entry.get("result") or {}
                if res.get("purpose") in {"booking_slot", "inquiry"} and isinstance(res.get("date"), str):
                    days.add(res["date"])
    return date.fromisoformat(next(iter(days))) if len(days) == 1 else None


def make_orchestrator_tools(
    db: AsyncIOMotorDatabase,
    user: User | None = None,
    holder: SnapshotHolder | None = None,
) -> list[BaseTool]:
    """Build Orchestrator tools with invariant JSON schemas (user/holder/lock resolve per turn via SalonContext)."""
    fallback_lock = asyncio.Lock()

    def _user(runtime: ToolRuntime[SalonContext, SalonState]) -> User:
        active = getattr(runtime.context, "user", None) or user
        if active is None:
            raise ValueError("Orchestrator tools require user on SalonContext or constructor")
        return active

    def _holder(runtime: ToolRuntime[SalonContext, SalonState]) -> SnapshotHolder:
        active = getattr(runtime.context, "holder", None) or holder
        if active is None:
            raise ValueError("Orchestrator tools require holder on SalonContext or constructor")
        return active

    def _lock(runtime: ToolRuntime[SalonContext, SalonState]) -> asyncio.Lock:
        return getattr(runtime.context, "turn_lock", None) or fallback_lock

    def _budget(active_user: User) -> list[BudgetMiddleware]:
        # Lời gọi model của agent con cũng tính vào `orch_llm_calls_per_user_per_hour`
        # (spec §3.3); `run_subagent` đặt nó trong cùng, dưới retry.
        return [BudgetMiddleware(db, str(active_user.id))]

    def _protect(runtime: ToolRuntime[SalonContext, SalonState]) -> None:
        if runtime.context.mark_protected is not None:
            runtime.context.mark_protected()

    @tool
    async def appointment_task(
        request: Annotated[str, Field(description=_APPOINTMENT_REQUEST_DESCRIPTION)],
        purpose: Annotated[AppointmentPurpose, Field(
            description=(
                'Use "book" for a new booking; "move" to reschedule or change an existing appointment; '
                '"cancel" to cancel an existing appointment; "inquiry" to list appointments or check '
                'open slots without holding.'
            ),
        )],
        runtime: ToolRuntime[SalonContext, SalonState],
    ) -> ToolMessage:
        """Check availability, validate booking or move slots, resolve existing appointments, or list upcoming appointments."""
        active_user = _user(runtime)
        snapshot = await _holder(runtime).current()
        active_rev = (
            snapshot.retime_revision.to_context_dict()
            if snapshot.retime_revision is not None
            else None
        )
        kd = resolve_known_day(
            active_rev,
            runtime.state["messages"],
            turn_id=runtime.context.turn_id,
            asked_at=runtime.context.asked_at,
        )
        return await run_subagent(
            APPOINTMENT,
            request=request,
            runtime=runtime,
            db=db,
            user=active_user,
            middleware=_budget(active_user),
            known_day=kd,
            snapshot=snapshot,
            retime_revision=active_rev,
            purpose=purpose,
        )

    @tool
    async def service_task(
        request: Annotated[str, Field(description=_SERVICE_REQUEST_DESCRIPTION)],
        purpose: Annotated[Literal["book", "change_service", "inquiry"], Field(
            description=(
                'Use "book" when identifying a service for a new booking (even if the customer also '
                'asks its price); use "change_service" ONLY when replacing the service on an existing '
                'appointment; use "inquiry" for standalone price lists or catalog-only questions.'
            ),
        )],
        runtime: ToolRuntime[SalonContext, SalonState],
    ) -> ToolMessage:
        """Look up active catalog services, price ranges in VND, and durations."""
        active_user = _user(runtime)
        return await run_subagent(
            SERVICE,
            request=request,
            runtime=runtime,
            db=db,
            user=active_user,
            middleware=_budget(active_user),
            purpose=purpose,
        )

    @tool
    async def shop_info_task(
        request: Annotated[str, Field(description=_REQUEST_DESCRIPTION)],
        runtime: ToolRuntime[SalonContext, SalonState],
    ) -> ToolMessage:
        """Read shop opening hours, closed days, or current busy status."""
        active_user = _user(runtime)
        return await run_subagent(
            SHOP_INFO,
            request=request,
            runtime=runtime,
            db=db,
            user=active_user,
            middleware=_budget(active_user),
            snapshot=await _holder(runtime).current(),
        )

    @tool
    async def propose_book(
        start_at: Annotated[str, Field(
            description="Exact ISO 8601 datetime with timezone offset copied from parse_time.iso or hold_slot.held.iso (never spoken text).",
        )],
        service_ids: Annotated[list[str], Field(
            description="Verified active service ids from service_task, or [] ONLY when no service was named.",
        )],
        runtime: ToolRuntime[SalonContext, SalonState],
    ) -> ToolMessage:
        """Create or queue a booking confirmation proposal."""
        _protect(runtime)
        content, artifact = await submit_proposal(
            db=db,
            user=_user(runtime),
            thread_id=runtime.context.thread_id,
            turn_id=runtime.context.turn_id,
            asked_at=runtime.context.asked_at,
            holder=_holder(runtime),
            messages=runtime.state["messages"],
            kind="book",
            start_at=start_at,
            service_ids=service_ids,
            lock=_lock(runtime),
        )
        return ToolMessage(
            content=json.dumps(content, ensure_ascii=False),
            artifact=artifact,
            name="propose_book",
            tool_call_id=runtime.tool_call_id,
            status="success",
        )

    @tool
    async def propose_move(
        target_id: Annotated[str, Field(
            description="Verified appointment_id from resolve_target or active re-time revision.",
        )],
        start_at: Annotated[str, Field(
            description="Exact ISO 8601 datetime with timezone offset copied from parse_time.iso or hold_slot.held.iso (never spoken text).",
        )],
        service_ids: Annotated[list[str], Field(
            description="Verified active service ids to replace current services, or [] ONLY to keep existing services when no service change was asked.",
        )],
        runtime: ToolRuntime[SalonContext, SalonState],
    ) -> ToolMessage:
        """Create or queue a reschedule confirmation proposal."""
        _protect(runtime)
        content, artifact = await submit_proposal(
            db=db,
            user=_user(runtime),
            thread_id=runtime.context.thread_id,
            turn_id=runtime.context.turn_id,
            asked_at=runtime.context.asked_at,
            holder=_holder(runtime),
            messages=runtime.state["messages"],
            kind="move",
            target_id=target_id,
            start_at=start_at,
            service_ids=service_ids,
            lock=_lock(runtime),
        )
        return ToolMessage(
            content=json.dumps(content, ensure_ascii=False),
            artifact=artifact,
            name="propose_move",
            tool_call_id=runtime.tool_call_id,
            status="success",
        )

    @tool
    async def propose_cancel(
        target_id: Annotated[str, Field(
            description="Verified appointment_id from resolve_target.",
        )],
        runtime: ToolRuntime[SalonContext, SalonState],
    ) -> ToolMessage:
        """Create or queue a cancellation confirmation proposal."""
        _protect(runtime)
        content, artifact = await submit_proposal(
            db=db,
            user=_user(runtime),
            thread_id=runtime.context.thread_id,
            turn_id=runtime.context.turn_id,
            asked_at=runtime.context.asked_at,
            holder=_holder(runtime),
            messages=runtime.state["messages"],
            kind="cancel",
            target_id=target_id,
            lock=_lock(runtime),
        )
        return ToolMessage(
            content=json.dumps(content, ensure_ascii=False),
            artifact=artifact,
            name="propose_cancel",
            tool_call_id=runtime.tool_call_id,
            status="success",
        )

    @tool
    async def remember_address(
        form: Annotated[SelfAddress, Field(
            description="How the customer said they want to be addressed.",
        )],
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
        active_user = _user(runtime)
        active_holder = _holder(runtime)
        await UserRepository(db).set_self_address(str(active_user.id), form)
        active_user.self_address = form
        active_holder.mark_stale()
        return Command(update={
            "messages": [ToolMessage(
                content=json.dumps({"ok": True}),
                name="remember_address",
                tool_call_id=runtime.tool_call_id,
            )],
        })

    return [
        appointment_task,
        shop_info_task,
        service_task,
        propose_book,
        propose_move,
        propose_cancel,
        remember_address,
    ]
