"""Thread-persistent salon workflow around the per-turn receptionist subgraph."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph, add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import Durability, interrupt
from motor.motor_asyncio import AsyncIOMotorDatabase
from typing_extensions import NotRequired, TypedDict

from app.agents.checkpoint import get_checkpointer
from app.agents.salon.booking.contracts import ApprovalPayload, ProposalInterruptResume
from app.agents.salon.booking.queue import (
    format_expired_drop_notice,
    promote_next_requests,
)
from app.agents.salon.orchestrator.agent import build_orchestrator
from app.agents.salon.orchestrator.decide import decide_and_advance
from app.agents.salon.orchestrator.middleware.turns import BUTTON_MARK
from app.agents.salon.orchestrator.state import SalonContext, SalonGraphState
from app.agents.salon.orchestrator.verify import build_finalize_reply_node
from app.agents.salon.shared.context import SnapshotHolder, address_phrase
from app.agents.salon.shared.ledger import TurnLedger
from app.agents.salon.shared.templates import BUTTON_STALE_REPLY, button_reply
from app.core.clock import to_local
from app.core.config import settings
from app.core.vi_format import format_vi_datetime
from app.models.proposal import Proposal
from app.models.service import canonical_service_id
from app.models.user import User
from app.services.proposal import ProposalService
from app.services.service_catalog import ServiceCatalogService

# Ghi checkpoint một lần khi lượt xong, lỗi hoặc dừng chờ khách xác nhận, thay
# vì sau từng bước. App sập giữa lượt thì khách gửi lại và lượt chạy lại từ đầu;
# lịch và đề xuất ghi riêng nên không mất. Đừng dùng "sync": LangGraph 1.2.16 lỗi
# với agent con `checkpointer=False`. Mọi chỗ chạy SalonGraph truyền giá trị này,
# đọc qua module (`graph_module.CHECKPOINT_DURABILITY`) để test thay được.
CHECKPOINT_DURABILITY: Durability = "exit"


class GraphInput(TypedDict):
    prepare_only: NotRequired[bool]


def approval_payload(proposal: Proposal, *, service_names: Sequence[str] = ()) -> ApprovalPayload:
    labels = {
        "book": ("Đặt lịch", "Không đặt"),
        "move": ("Đổi lịch", "Không đổi"),
        "cancel": ("Hủy lịch", "Không hủy"),
    }
    title, reject = labels[proposal.kind]
    actions = [{"action": "approve", "label": title if proposal.kind == "cancel" else "Đồng ý"}]
    if proposal.kind != "cancel":
        actions.append({"action": "change_time", "label": "Chọn giờ khác"})
    actions.append({"action": "reject", "label": reject})
    svc_part = f" ({', '.join(service_names)})" if service_names else ""
    return {
        "type": "booking_proposal",
        "proposal_id": str(proposal.id),
        "kind": proposal.kind,
        "expires_at": to_local(proposal.expires_at).isoformat(),
        "actions": actions,  # type: ignore[typeddict-item]
        "summary": f"{title}{svc_part} {format_vi_datetime(proposal.start_at)}",
    }


def approval_gate(state: SalonGraphState, runtime: Runtime[SalonContext]):
    response = interrupt(state["proposal_interrupt_payload"], response_schema=ProposalInterruptResume)
    return {"resume_request": response, "resume_turn_id": runtime.context.turn_id}


def build_salon_graph(
    db: AsyncIOMotorDatabase,
    user: User | None = None,
    holder: SnapshotHolder | None = None,
) -> CompiledStateGraph:
    proposals = ProposalService(db)
    ledger = TurnLedger(db)

    def _user(ctx: SalonContext) -> User:
        active = ctx.user or user
        if active is None:
            raise ValueError("SalonGraph requires user on SalonContext or constructor")
        return active

    def _holder(ctx: SalonContext) -> SnapshotHolder:
        active = ctx.holder or holder
        if active is None:
            raise ValueError("SalonGraph requires holder on SalonContext or constructor")
        return active

    async def turn_entry(state: SalonGraphState, runtime: Runtime[SalonContext], config: RunnableConfig):
        ctx = runtime.context
        active_user = _user(ctx)
        if ctx.user_id != str(active_user.id) or ctx.thread_id != config["configurable"]["thread_id"]:
            raise ValueError("customer context mismatch")
        if state.get("prepare_only", False):
            live = await proposals.get_live_pending(active_user, thread_id=ctx.thread_id)
            return {
                "prepare_only": False,
                "prepared_turn_id": ctx.turn_id,
                "resume_request": None,
                "resume_turn_id": None,
                "decision_target": None,
                "decision_action": None,
                "proposal_interrupt_payload": None,
                "entry_route": "prepare_approval" if live is not None else END,
            }

        request = state.get("resume_request") or {} if state.get("resume_turn_id") == ctx.turn_id else {}
        action = request.get("action", "message")
        button = action != "message"
        target = (state.get("proposal_interrupt_payload") or {}).get("proposal_id")
        message = request.get("message", ctx.question) if not button else {
            "approve": "Đồng ý", "reject": "Từ chối", "change_time": "Chọn giờ khác"}[action]
        opener = HumanMessage(message, id=f"turn-{ctx.turn_id}",
                              additional_kwargs={BUTTON_MARK: True} if button else {})

        dropped_notices: list[str] = []
        dropped_proposal_ids: list[str] = []
        dropped_retime_proposal_ids: list[str] = []
        if not button:
            drops = await proposals.expire_and_collect_unreported_drops(
                active_user, thread_id=ctx.thread_id, now=ctx.asked_at,
            )
            needed_sids: set[str] = set()
            retime_item_groups: list[tuple[str, list[dict]]] = []
            for exp_rev_prop in drops.expired_retimes:
                if exp_rev_prop.retime_revision is None:
                    continue
                rev_dict = exp_rev_prop.retime_revision.to_context_dict()
                items = [rev_dict, *(rev_dict.get("next_requests") or [])]
                for it in items:
                    needed_sids.update(canonical_service_id(s) for s in (it.get("service_ids") or []))
                retime_item_groups.append((str(exp_rev_prop.id), items))
            for exp_prop in drops.queued_proposals:
                for q in (exp_prop.recovery.request.get("next_requests") if exp_prop.recovery else []) or []:
                    needed_sids.update(canonical_service_id(s) for s in (q.get("service_ids") or []))

            found_svcs = await ServiceCatalogService(db).lookup_by_ids(list(needed_sids)) if needed_sids else {}
            catalog_names = {sid: svc.name for sid, svc in found_svcs.items()}
            addr = address_phrase(active_user)
            for prop_id, items in retime_item_groups:
                msg = format_expired_drop_notice(items, address=addr, catalog_names=catalog_names)
                if msg:
                    dropped_notices.append(msg)
                    dropped_retime_proposal_ids.append(prop_id)
            for exp_prop in drops.queued_proposals:
                q_items = (exp_prop.recovery.request.get("next_requests") if exp_prop.recovery else []) or []
                msg = format_expired_drop_notice(q_items, address=addr, catalog_names=catalog_names)
                if msg:
                    dropped_notices.append(msg)
                    dropped_proposal_ids.append(str(exp_prop.id))

        return {
            "decision_route": "prepare_approval",
            "decision_status": None,
            "dropped_notices": dropped_notices,
            "dropped_proposal_ids": dropped_proposal_ids,
            "dropped_retime_proposal_ids": dropped_retime_proposal_ids,
            "turn_kind": "button" if button else "typed",
            "turn_id": ctx.turn_id,
            "last_customer_at": ctx.asked_at.isoformat(),
            "prepare_only": False,
            "prepared_turn_id": None,
            "resume_request": None,
            "resume_turn_id": None,
            "decision_action": action if button else None,
            "decision_target": target if button else None,
            "proposal_interrupt_payload": None,
            "entry_route": "decision" if button else "orchestrator",
            "messages": add_messages(state.get("messages", []), [opener]),
        }

    async def decision(state: SalonGraphState, runtime: Runtime[SalonContext]):
        ctx = runtime.context
        active_user = _user(ctx)
        active_holder = _holder(ctx)
        action = state["decision_action"]
        target = state["decision_target"]
        record = await ledger.decision_for_turn(user_id=ctx.user_id, thread_id=ctx.thread_id, turn_id=ctx.turn_id)

        decision_status = "stale"
        decision_route = END
        outcome = None

        if record is not None:
            if record.decision.proposal_id == target and record.decision.outcome != "not_approvable":
                proposal = await proposals.get(active_user, record.decision.proposal_id, thread_id=ctx.thread_id)
                if proposal is not None:
                    promo = await promote_next_requests(
                        db,
                        active_user,
                        thread_id=ctx.thread_id,
                        proposal=proposal,
                        outcome=record.decision,
                        asked_at=ctx.asked_at,
                        holder=active_holder,
                        ledger=ledger,
                        turn_id=ctx.turn_id,
                    )
                    outcome = promo.outcome or record.decision
                else:
                    outcome = record.decision
                decision_status = "decided"
                decision_route = "prepare_approval"
        else:
            res = await decide_and_advance(
                db,
                active_user,
                proposal_id=target,
                label="change" if action == "change_time" else action,
                change="time" if action == "change_time" else None,
                thread_id=ctx.thread_id,
                holder=active_holder,
                asked_at=ctx.asked_at,
                ledger=ledger,
                turn_id=ctx.turn_id,
            )
            decision_status = res.status
            outcome = res.outcome
            decision_route = END if res.status == "stale" else "prepare_approval"

        snapshot = await active_holder.current()
        address = snapshot.customer.address_phrase
        if decision_status == "invalid_action":
            reply = "Đề xuất hủy lịch chỉ có thể xác nhận hoặc từ chối."
        elif decision_status == "stale" or outcome is None:
            reply = BUTTON_STALE_REPLY.format(address=address)
        elif outcome.outcome == "superseded":
            reply = f"{address[:1].upper() + address[1:]} muốn chọn khung giờ nào?"
        else:
            reply = button_reply(outcome, address=address, shop_phone=settings.shop_phone, today=snapshot.today)

        return {
            "decision_status": decision_status,
            "decision_route": decision_route,
            "resume_request": None,
            "decision_target": None,
            "decision_action": None,
            "messages": add_messages(state["messages"], [AIMessage(
                reply, id=f"reply-{ctx.turn_id}", additional_kwargs={"salon_source": "code"})]),
        }

    async def prepare_approval(state: SalonGraphState, runtime: Runtime[SalonContext]) -> dict:
        ctx = runtime.context
        proposal = await proposals.get_live_pending(_user(ctx), thread_id=ctx.thread_id)
        if proposal is None:
            return {
                "proposal_interrupt_payload": None,
                "resume_request": None,
                "decision_target": None,
            }
        snames = await proposals.resolve_service_names(proposal)
        return {
            "proposal_interrupt_payload": approval_payload(proposal, service_names=snames),
            "resume_request": None,
            "decision_target": None,
        }

    graph = StateGraph(SalonGraphState, context_schema=SalonContext, input_schema=GraphInput)
    graph.add_node("turn_entry", turn_entry)
    graph.add_node("orchestrator", build_orchestrator(db, user, holder))
    graph.add_node("finalize_reply", build_finalize_reply_node(db, user, holder))
    graph.add_node("decision", decision)
    graph.add_node("prepare_approval", prepare_approval)
    graph.add_node("approval_gate", approval_gate)
    graph.add_edge(START, "turn_entry")
    graph.add_conditional_edges("turn_entry", lambda state: state["entry_route"],
                                ["orchestrator", "decision", "prepare_approval", END])
    graph.add_edge("orchestrator", "finalize_reply")
    graph.add_edge("finalize_reply", "prepare_approval")
    graph.add_conditional_edges(
        "decision",
        lambda state: state.get("decision_route", "prepare_approval"),
        [END, "prepare_approval"],
    )
    graph.add_conditional_edges("prepare_approval", lambda state: "approval_gate" if
                                state.get("proposal_interrupt_payload") else END, ["approval_gate", END])
    graph.add_edge("approval_gate", "turn_entry")
    return graph.compile(checkpointer=get_checkpointer(), name="SalonGraph")


@dataclass
class _GraphCacheEntry:
    db: AsyncIOMotorDatabase
    checkpointer: Any
    store: Any
    agent_model_builder: Any
    summary_model_builder: Any
    limits: tuple[int, int, int, int]
    graph: CompiledStateGraph


_CACHED_GRAPH: _GraphCacheEntry | None = None


def get_salon_graph(db: AsyncIOMotorDatabase) -> CompiledStateGraph:
    """Return the process-cached compiled SalonGraph (auto-rebuilds if wiring or settings change)."""
    global _CACHED_GRAPH
    from app.agents.salon.memory.store import get_store
    from app.agents.salon.orchestrator import agent as agent_module
    from app.agents.salon.orchestrator import middleware as middleware_pkg

    cp = get_checkpointer()
    st = get_store()
    limits = (
        settings.salon_model_calls_per_turn,
        settings.salon_tool_calls_per_turn,
        settings.salon_summary_trigger_tokens,
        settings.salon_summary_keep_messages,
    )
    entry = _CACHED_GRAPH
    if (
        entry is not None
        and entry.db is db
        and entry.checkpointer is cp
        and entry.store is st
        and entry.agent_model_builder is agent_module.build_chat_model
        and entry.summary_model_builder is middleware_pkg.build_chat_model
        and entry.limits == limits
    ):
        return entry.graph
    compiled = build_salon_graph(db)
    _CACHED_GRAPH = _GraphCacheEntry(
        db=db,
        checkpointer=cp,
        store=st,
        agent_model_builder=agent_module.build_chat_model,
        summary_model_builder=middleware_pkg.build_chat_model,
        limits=limits,
        graph=compiled,
    )
    return compiled


def reset_salon_graph() -> None:
    """Clear the cached compiled SalonGraph (for lifespan shutdown and test isolation)."""
    global _CACHED_GRAPH
    _CACHED_GRAPH = None
