"""Thread-persistent salon workflow around the per-turn receptionist subgraph."""
from __future__ import annotations

from datetime import datetime

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph, add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from motor.motor_asyncio import AsyncIOMotorDatabase
from typing_extensions import NotRequired, TypedDict

from app.agents.checkpoint import get_checkpointer
from app.agents.salon.booking.contracts import ProposalInterruptResume
from app.agents.salon.booking.controller import BookingIntentController
from app.agents.salon.booking.lifecycle import reconcile
from app.agents.salon.guard.templates import BUTTON_STALE_REPLY, button_reply
from app.agents.salon.orchestrator.agent import build_orchestrator
from app.agents.salon.orchestrator.decide import decide_and_advance
from app.agents.salon.orchestrator.middleware.turns import BUTTON_MARK
from app.agents.salon.orchestrator.state import SalonContext, SalonGraphState
from app.agents.salon.shared.context import SnapshotHolder
from app.agents.salon.shared.schemas import PendingOutcome
from app.agents.salon.turn.ledger import TurnLedger
from app.core.clock import to_local
from app.core.config import settings
from app.core.vi_format import format_vi_datetime
from app.models.proposal import Proposal
from app.models.user import User
from app.services.proposal import ProposalService


class GraphInput(TypedDict):
    prepare_only: NotRequired[bool]


def approval_payload(proposal: Proposal) -> dict:
    labels = {"book": ("Đặt lịch", "Không đặt"), "move": ("Đổi lịch", "Không đổi"),
              "cancel": ("Hủy lịch", "Không hủy")}
    title, reject = labels[proposal.kind]
    actions = [{"action": "approve", "label": title if proposal.kind == "cancel" else "Đồng ý"}]
    if proposal.kind != "cancel":
        actions.append({"action": "change_time", "label": "Chọn giờ khác"})
    actions.append({"action": "reject", "label": reject})
    return {"type": "booking_proposal", "proposal_id": str(proposal.id), "kind": proposal.kind,
            "expires_at": to_local(proposal.expires_at).isoformat(), "actions": actions,
            "summary": f"{title} {format_vi_datetime(proposal.start_at)}"}


def approval_gate(state: SalonGraphState, runtime: Runtime[SalonContext]):
    response = interrupt(state["proposal_interrupt_payload"], response_schema=ProposalInterruptResume)
    return {"resume_request": response, "resume_turn_id": runtime.context.turn_id}


def build_salon_graph(db: AsyncIOMotorDatabase, user: User, holder: SnapshotHolder) -> CompiledStateGraph:
    proposals = ProposalService(db)
    ledger = TurnLedger(db)

    async def live(thread_id: str) -> Proposal | None:
        row = await proposals.repo.outstanding(str(user.id), thread_id=thread_id)
        if row:
            row = await proposals.get(user, str(row.id), thread_id=thread_id)
        return row if row and row.status == "pending" else None

    async def turn_entry(state: SalonGraphState, runtime: Runtime[SalonContext], config: RunnableConfig):
        ctx = runtime.context
        if ctx.user_id != str(user.id) or ctx.thread_id != config["configurable"]["thread_id"]:
            raise ValueError("customer context mismatch")
        prepare = state.get("prepare_only", False)
        restored = await reconcile(
            state, db=db, user=user, thread_id=ctx.thread_id, holder=holder, asked_at=ctx.asked_at,
            recovery_turn_id=None if prepare else ctx.turn_id)
        intent = restored.get("booking_intent", state.get("booking_intent"))
        if prepare:
            if intent and ctx.asked_at >= datetime.fromisoformat(intent["expires_at"]):
                restored["booking_intent"] = None
            return {**restored, "prepare_only": False, "prepared_turn_id": ctx.turn_id, "resume_request": None, "resume_turn_id": None,
                    "decision_target": None, "decision_action": None,
                    "entry_route": "prepare_approval" if await live(ctx.thread_id) else END,
                    "proposal_interrupt_payload": None}

        request = {}
        if state.get("resume_turn_id") == ctx.turn_id:
            request = state.get("resume_request") or {}
        if state.get("booking_committed_turn_id") == ctx.turn_id:
            # Re-entering a checkpointed operation must keep its original commit
            # fence even when Mongo has no missing transaction to reconcile.
            restored = {**{k: state[k] for k in ("booking_committed_turn_id", "booking_commit_result",
                                                  "booking_control_result", "pending_outcome") if k in state}, **restored}
        action = request.get("action", "message")
        button = action != "message"
        target = (state.get("proposal_interrupt_payload") or {}).get("proposal_id")
        message = request.get("message", ctx.question) if not button else {
            "approve": "Đồng ý", "reject": "Từ chối", "change_time": "Chọn giờ khác"}[action]
        opener = HumanMessage(message, id=f"turn-{ctx.turn_id}",
                              additional_kwargs={BUTTON_MARK: True} if button else {})
        return {"turn_facts": [], "failed_calls": [], "proposals_created": 0, "decide_calls": 0,
                "guard_rewrites": 0, "announced_turn_ids": [], "booking_commit_result": None,
                "booking_control_result": None, "booking_committed_turn_id": None, "pending_outcome": None,
                **restored, "booking_intent": BookingIntentController.start_turn(intent, ctx.asked_at),
                "pending_decided": bool((restored.get("booking_control_result") or {}).get("decision")),
                "turn_kind": "button" if button else "typed", "turn_id": ctx.turn_id,
                "last_customer_at": ctx.asked_at.isoformat(), "prepare_only": False, "prepared_turn_id": None,
                "resume_request": None, "resume_turn_id": None, "decision_action": action if button else None,
                "decision_target": target if button else None, "proposal_interrupt_payload": None,
                "entry_route": "decision" if button else "orchestrator",
                "messages": add_messages(state.get("messages", []), [opener])}

    async def decision(state: SalonGraphState, runtime: Runtime[SalonContext]):
        ctx = runtime.context
        action = state["decision_action"]
        target = state["decision_target"]
        record = await ledger.decision_for_turn(user_id=ctx.user_id, thread_id=ctx.thread_id, turn_id=ctx.turn_id)
        conflict = (state.get("booking_commit_result") or {}).get("code") == "proposal_invariant_conflict"
        if conflict or (record and record.decision.proposal_id != target):
            patch = {"booking_control_result": {"status": "rejected", "code": "proposal_invariant_conflict"}}
            if record is None:
                # A different live proposal fences replay. A fresh press still
                # targets the consumed gate and ends stale if that target closed.
                original = await proposals.get(user, target, thread_id=ctx.thread_id)
                if original is None or original.status != "pending":
                    patch = {"booking_control_result": {"status": "stale"}, "booking_commit_result": None}
                    intent = state.get("booking_intent") or {}
                    if original and original.status == "expired" and intent.get("blocked_by_proposal_id") == target:
                        patch["booking_intent"] = None
        elif record:
            # The Mongo transaction won before this node checkpointed. Reconcile
            # restored its outcome and any promoted queue head at turn entry.
            result = record.decision.model_dump(mode="json")
            patch = {"pending_outcome": result, "booking_control_result": {
                **(state.get("booking_control_result") or {}), "decision": result, "status": result["outcome"]}}
        else:
            patch = await decide_and_advance(
                state, proposal_id=target, label="change" if action == "change_time" else action,
                change="time" if action == "change_time" else None, db=db, user=user, thread_id=ctx.thread_id,
                holder=holder, asked_at=ctx.asked_at, ledger=ledger, turn_id=ctx.turn_id)
        snapshot = await holder.current()
        address = snapshot.customer.address_phrase
        control = patch.get("booking_control_result", {})
        if control.get("code") == "invalid_action_for_proposal":
            reply = "Đề xuất hủy lịch chỉ có thể xác nhận hoặc từ chối."
        elif not patch.get("pending_outcome"):
            reply = BUTTON_STALE_REPLY.format(address=address)
        elif patch["pending_outcome"]["outcome"] == "superseded":
            reply = f"{address[:1].upper() + address[1:]} muốn chọn khung giờ nào?"
        else:
            result = PendingOutcome.model_validate(patch["pending_outcome"])
            reply = button_reply(result, address=address, shop_phone=settings.shop_phone, today=snapshot.today)
        return {**patch, "pending_decided": bool(patch.get("pending_outcome")),
                "resume_request": None, "decision_target": None, "decision_action": None,
                "messages": add_messages(state["messages"], [AIMessage(
                    reply, id=f"reply-{ctx.turn_id}", additional_kwargs={"salon_source": "code"})])}

    async def prepare_approval(state: SalonGraphState, runtime: Runtime[SalonContext]):
        proposal = await live(runtime.context.thread_id)
        return {"proposal_interrupt_payload": approval_payload(proposal) if proposal else None,
                "resume_request": None, "decision_target": None}

    graph = StateGraph(SalonGraphState, context_schema=SalonContext, input_schema=GraphInput)
    graph.add_node("turn_entry", turn_entry)
    graph.add_node("orchestrator", build_orchestrator(db, user, holder))
    graph.add_node("decision", decision)
    graph.add_node("prepare_approval", prepare_approval)
    graph.add_node("approval_gate", approval_gate)
    graph.add_edge(START, "turn_entry")
    graph.add_conditional_edges("turn_entry", lambda state: state["entry_route"],
                                ["orchestrator", "decision", "prepare_approval", END])
    graph.add_edge("orchestrator", "prepare_approval")
    graph.add_conditional_edges("decision", lambda state: END if (
        state.get("booking_control_result") or {}).get("status") == "stale" else "prepare_approval",
        [END, "prepare_approval"])
    graph.add_conditional_edges("prepare_approval", lambda state: "approval_gate" if
                                state.get("proposal_interrupt_payload") else END, ["approval_gate", END])
    graph.add_edge("approval_gate", "turn_entry")
    return graph.compile(checkpointer=get_checkpointer(), name="SalonGraph")
