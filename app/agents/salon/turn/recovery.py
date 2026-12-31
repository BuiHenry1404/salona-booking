"""Gate input resolution, crash recovery, fallback synthesis, and live card projections."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Optional

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.types import Command
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.salon.booking.queue import promote_next_requests
from app.agents.salon.orchestrator import graph as graph_module
from app.agents.salon.orchestrator.middleware.turn_start import broken_message_ids
from app.agents.salon.orchestrator.middleware.turns import BUTTON_MARK, has_calls
from app.agents.salon.orchestrator.state import SalonContext, SalonGraphState
from app.agents.salon.orchestrator.verify import code_fallback_reply
from app.agents.salon.shared.artifacts import (
    artifact_facts,
    current_artifacts,
    is_verify_hint,
)
from app.agents.salon.shared.ledger import EndedBy
from app.agents.salon.shared.schemas import PendingOutcome
from app.agents.salon.shared.templates import BUTTON_STALE_REPLY, button_reply
from app.agents.salon.turn.events import AgentEvent, current_interrupt
from app.agents.salon.turn.types import (
    CODE_SOURCE,
    TurnAnswer,
    TurnHandle,
    TurnRejected,
    is_same_turn,
    turn_segment,
)
from app.core.clock import now_utc, to_local
from app.core.config import settings
from app.core.vi_format import format_vi_datetime
from app.models.user import User
from app.services.proposal import ProposalService


def final_answer(turn: TurnHandle, state: dict, opener: HumanMessage) -> TurnAnswer | None:
    """Extract the final plain-text AIMessage for this turn from checkpointed state."""
    segment = turn_segment(list(state.get("messages", [])), opener.id)
    reply = segment[-1] if segment else None
    if not isinstance(reply, AIMessage) or has_calls(reply) or not reply.text.strip():
        return None
    code = reply.additional_kwargs.get("salon_source") == "code"
    same = is_same_turn(state, turn.turn_id)
    facts = artifact_facts(current_artifacts(segment, turn.turn_id)) if same else []
    ended_by: EndedBy = "fallback" if code else "answer"
    if turn.kind == "button":
        ended_by = "stale_button" if state.get("decision_status") == "stale" else "button"
    return TurnAnswer(reply.text, "code" if code else "llm", ended_by, facts)


async def live_projections(db: AsyncIOMotorDatabase, user: User, thread_id: str, snapshot):
    """Return `(interrupt, proposal_card)` when the checkpoint gate matches a live pending proposal."""
    current = current_interrupt(snapshot)
    if current:
        proposal = await ProposalService(db).get(user, current["value"]["proposal_id"], thread_id=thread_id)
        if proposal and proposal.status == "pending" and proposal.expires_at > now_utc():
            return current, {
                "id": str(proposal.id),
                "kind": proposal.kind,
                "expires_at": to_local(proposal.expires_at).isoformat(),
                "when_spoken": format_vi_datetime(proposal.start_at),
            }
    return None, None


async def turn_projections(turn: TurnHandle):
    snapshot = await turn.agent.aget_state(turn.config)
    if snapshot.values.get("turn_id") != turn.turn_id:
        return None, None
    return await live_projections(turn.db, turn.user, turn.thread_id, snapshot)


async def mark_dropped_reported(
    db: AsyncIOMotorDatabase,
    user: User,
    thread_id: str,
    state_values: dict | None,
) -> None:
    values = state_values or {}
    await ProposalService(db).mark_drops_reported(
        user,
        thread_id=thread_id,
        proposal_ids=values.get("dropped_proposal_ids") or (),
        retime_proposal_ids=values.get("dropped_retime_proposal_ids") or (),
    )


async def recover_fallback(
    turn: TurnHandle,
    opener: HumanMessage,
    context: SalonContext,
    *,
    limit: bool,
) -> Optional[TurnAnswer]:
    """Synthesize a grounded code reply when the graph fails/hits limits after doing partial work."""
    snapshot = await turn.agent.aget_state(turn.config, subgraphs=True)
    state = dict(snapshot.values or {})
    for task in snapshot.tasks:
        child = getattr(task.state, "values", None)
        if task.name == "orchestrator" and isinstance(child, dict) and child.get("turn_id") == turn.turn_id:
            state.update({key: value for key, value in child.items() if key in SalonGraphState.__annotations__})
    messages = list(state.get("messages", []))
    segment = turn_segment(messages, opener.id)
    if not segment:
        messages.append(opener)
    state["messages"] = messages
    facts = artifact_facts(current_artifacts(segment, turn.turn_id))
    live_prop = await ProposalService(turn.db).get_live_pending(turn.user, thread_id=turn.thread_id)
    if not (limit or facts or live_prop is not None or state.get("dropped_notices")):
        return None
    text = await code_fallback_reply(turn.db, turn.holder, state, context)
    drop = set(broken_message_ids(segment))
    drop.update(
        m.id
        for m in segment
        if m.id is not None and (is_verify_hint(m) or (isinstance(m, AIMessage) and not m.tool_calls))
    )
    reply_id = f"reply-{turn.turn_id}"
    messages = [m for m in messages if m.id not in drop and m.id != reply_id]
    messages.append(AIMessage(text, id=reply_id, additional_kwargs=dict(CODE_SOURCE)))
    state["turn_id"] = turn.turn_id
    state["messages"] = messages
    await turn.agent.aupdate_state(turn.config, state, as_node="finalize_reply")
    await turn.agent.ainvoke(
        {"prepare_only": True}, turn.config, context=context,
        durability=graph_module.CHECKPOINT_DURABILITY,
    )
    return TurnAnswer(text, "code", "limit" if limit else "fallback", facts)


async def resolve_gate_input(turn: TurnHandle, record: dict, context: SalonContext):
    """Resolve the execution graph input (`Command(resume=...)`, `{"prepare_only": False}`, or `None`)."""
    snapshot = await turn.agent.aget_state(turn.config)
    current = current_interrupt(snapshot)
    expected = record.get("interrupt_id") or record.get("bound_interrupt_id")
    request = record["request"]
    legacy = request.get("proposal_id")
    text = request["action"] == "message"
    state = snapshot.values
    mode = record.get("dispatch_mode")

    if mode == "ordinary":
        checkpoint_id = snapshot.config["configurable"].get("checkpoint_id")
        if current or (state.get("turn_id") != turn.turn_id and checkpoint_id != record.get("dispatch_checkpoint_id")):
            raise TurnRejected("stale")
        return {"prepare_only": False}

    if not text and not current and mode == "resume" and record["execution_interrupt_id"] == expected:
        target = record["execution_proposal_id"]
        entry = {"action": request["action"], "client_message_id": record["client_message_id"]}
        if (
            (
                snapshot.next == ("decision",)
                and state.get("turn_id") == turn.turn_id
                and state.get("decision_target") == target
                and state.get("decision_action") == request["action"]
            )
            or (
                snapshot.next == ("turn_entry",)
                and state.get("resume_turn_id") == turn.turn_id
                and state.get("resume_request") == entry
                and (state.get("proposal_interrupt_payload") or {}).get("proposal_id") == target
            )
        ):
            # Restart only this authenticated button's already-persisted deterministic node.
            return None

    prepared = text and state.get("prepared_turn_id") == turn.turn_id
    if not current or prepared:
        prior_id = snapshot.values.get("resume_turn_id") or snapshot.values.get("turn_id")
        prior = await turn.ledger.reservation(prior_id) if (snapshot.next or prepared) and prior_id else None
        if prior and (prior["user_id"] != str(turn.user.id) or prior["thread_id"] != turn.thread_id):
            raise TurnRejected("stale")
        lost_gate = (prior or {}).get("execution_interrupt_id")
        target = (prior or {}).get("execution_proposal_id")
        own_execution = prior_id == turn.turn_id and lost_gate == record.get("execution_interrupt_id")
        recover = text and lost_gate and (expected is None or expected == lost_gate or own_execution)
        bootstrap = False
        if not current and not expected and not lost_gate and (text or legacy):
            candidate = await ProposalService(turn.db).get_live_pending(turn.user, thread_id=turn.thread_id)
            if candidate is not None:
                bootstrap = not legacy or str(candidate.id) == legacy
                if bootstrap:
                    target = str(candidate.id)
        if recover or bootstrap:
            if recover:
                expected = lost_gate
            if not prepared:
                await turn.agent.ainvoke(
                    {"prepare_only": True}, turn.config, context=context,
                    durability=graph_module.CHECKPOINT_DURABILITY,
                )
                snapshot = await turn.agent.aget_state(turn.config)
                current = current_interrupt(snapshot)
            if current and current["value"]["proposal_id"] != target:
                raise TurnRejected("stale")
        elif expected and not (
            current
            and current["id"] == record.get("execution_interrupt_id")
            and current["value"]["proposal_id"] == record.get("execution_proposal_id")
        ):
            raise TurnRejected("stale")
    elif current and expected and expected != current["id"]:
        raise TurnRejected("stale")

    if not current:
        if not text:
            raise TurnRejected("stale")
        await turn.ledger.ordinary(turn.turn_id, snapshot.config["configurable"].get("checkpoint_id"))
        return {"prepare_only": False}
    if legacy and current["value"]["proposal_id"] != legacy:
        raise TurnRejected("stale")
    await turn.ledger.execution(turn.turn_id, current, expected or current["id"])
    if current != current_interrupt(await turn.agent.aget_state(turn.config)):
        raise TurnRejected("stale")
    value = {"client_message_id": record["client_message_id"], "action": request["action"]}
    if text:
        value["message"] = request["message"]
    return Command(resume={current["id"]: value})


async def recover_checkpoint_answer(
    turn: TurnHandle,
    record: dict,
    context: SalonContext,
    opener: HumanMessage,
) -> TurnAnswer | None:
    """Recover an accepted turn after a process crash before envelope publication."""
    snapshot = await turn.agent.aget_state(turn.config)
    if snapshot.values.get("turn_id") == turn.turn_id and (not snapshot.next or current_interrupt(snapshot)):
        answer = final_answer(turn, snapshot.values, opener)
        if answer is not None:
            return answer
    if not record.get("decision"):
        return None

    receipt = PendingOutcome.model_validate(record["decision"])
    if receipt.proposal_id != record.get("execution_proposal_id") and turn.kind == "button":
        raise TurnRejected("conflict")
    if receipt.outcome == "not_approvable":
        data = await turn.holder.current()
        return TurnAnswer(BUTTON_STALE_REPLY.format(address=data.customer.address_phrase), "code", "stale_button")

    current = current_interrupt(snapshot)
    original_gate = current and current["id"] == record.get("execution_interrupt_id")
    unfinished = not current and snapshot.values.get("turn_id") in (None, turn.turn_id)
    if original_gate or unfinished:
        proposal = await ProposalService(turn.db).get(turn.user, receipt.proposal_id, thread_id=turn.thread_id)
        if proposal is not None:
            promo = await promote_next_requests(
                turn.db,
                turn.user,
                thread_id=turn.thread_id,
                proposal=proposal,
                outcome=receipt,
                asked_at=turn.asked_at,
                holder=turn.holder,
                ledger=turn.ledger,
                turn_id=turn.turn_id,
            )
            receipt = promo.outcome or receipt

    data = await turn.holder.current()
    address = data.customer.address_phrase
    if receipt.outcome == "superseded":
        reply = f"{address[:1].upper() + address[1:]} muốn chọn khung giờ nào?"
    else:
        reply = button_reply(receipt, address=address, shop_phone=settings.shop_phone, today=data.today)

    if original_gate or unfinished:
        messages = list(snapshot.values.get("messages", []))
        if not turn_segment(messages, opener.id):
            if turn.kind == "button":
                label = {"approve": "Đồng ý", "reject": "Từ chối", "change_time": "Chọn giờ khác"}
                opener = HumanMessage(
                    label[record["request"]["action"]],
                    id=opener.id,
                    additional_kwargs={BUTTON_MARK: True},
                )
            messages.append(opener)
        reply_id = f"reply-{turn.turn_id}"
        messages = [m for m in messages if m.id != reply_id]
        messages.append(AIMessage(reply, id=reply_id, additional_kwargs=dict(CODE_SOURCE)))
        await turn.agent.aupdate_state(
            turn.config,
            {"turn_id": turn.turn_id, "decision_status": "decided", "messages": messages},
            as_node="orchestrator",
        )
        await turn.agent.ainvoke(
            {"prepare_only": True}, turn.config, context=context,
            durability=graph_module.CHECKPOINT_DURABILITY,
        )
    return TurnAnswer(reply, "code", "button" if turn.kind == "button" else "fallback")


async def recover_unpublished(
    turn: TurnHandle,
    record: dict,
    *,
    publish: Callable[..., Awaitable[AgentEvent]],
) -> AgentEvent | None:
    """Find this exact invocation's last guarded answer even if later turns consumed its gate."""
    async for snap in turn.agent.aget_state_history(turn.config, filter={"salon_turn_id": turn.turn_id}):
        if snap.values.get("turn_id") != turn.turn_id:
            continue
        current = current_interrupt(snap)
        if snap.next and not current:
            continue
        opener = HumanMessage(record["request"].get("message", ""), id=turn.opener_id)
        answer = final_answer(turn, snap.values, opener)
        if answer is None:
            continue
        proposal = None
        if current:
            value = current["value"]
            original = await ProposalService(turn.db).get_owned_raw(
                turn.user, value["proposal_id"], thread_id=turn.thread_id,
            )
            if original is None or original.kind != value["kind"]:
                raise TurnRejected("stale")
            proposal = {
                "id": value["proposal_id"],
                "kind": value["kind"],
                "expires_at": value["expires_at"],
                "when_spoken": format_vi_datetime(original.start_at),
            }
        event = await publish(turn, record, answer, current, proposal, datetime.fromisoformat(snap.created_at))
        if record["kind"] == "typed":
            await mark_dropped_reported(turn.db, turn.user, turn.thread_id, snap.values)
        return event
    return None
