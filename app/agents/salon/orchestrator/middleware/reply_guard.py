"""Validate structured replies after commit, with one grounded rewrite or fallback."""
import json

from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain_core.messages import AIMessage, HumanMessage

from app.agents.salon.guard.planner import build_plan
from app.agents.salon.guard.results import (
    artifact_facts,
    build_turn_results,
    current_artifacts,
)
from app.agents.salon.guard.templates import grounded_fallback, with_taken
from app.agents.salon.guard.validator import validate
from app.agents.salon.orchestrator.middleware.turns import (
    GUARD_HINT_MARK,
    clean_model_output,
    current_question,
    previous_replies,
    waiting_for_tools,
)
from app.agents.salon.orchestrator.state import SalonContext, SalonState
from app.agents.salon.shared.context import pending_view
from app.agents.salon.shared.schemas import ProposalFact
from app.agents.salon.turn.ledger import TurnLedger
from app.core.clock import now_utc
from app.core.config import settings
from app.core.logging import get_logger
from app.repositories.proposal import ProposalRepository

logger = get_logger(__name__)

HINTS = {
    "bad_tool_call": "Send valid tool arguments.",
    "missing_outcome": "Return a final TurnOutcomeDict with a reply and booking decision.",
    "must_decide_pending": "Resolve the existing proposal using decide_pending before changing the booking.",
    "invalid_booking_outcome": "Correct the booking action and transitions, or keep the current intent.",
    "invalid_booking_evidence": "Use only verified booking values from this turn's tool results, or keep the intent.",
    "proposal_invariant_conflict": "The proposal changed. Ground the reply in the current state.",
    "ungrounded_booking_claim": ("Use the verified decision. If the proposal is pending, present the service "
                                 "and time as proposed and ask the customer to confirm on the card. "
                                 "Only a matching approval completes the booking."),
    "unknown_time": "Mention only times supported by the facts.",
    "unknown_price": "Mention only prices in this turn's verified ranges.",
    "wrong_service": "Name only services verified for this turn.",
    "taken_mentioned": "Omit the occupied times that code reports separately.",
    "machine_time": "Use spoken Vietnamese times.",
    "machine_price": "Write the verified price in spoken Vietnamese.",
    "missing_phone": "Give the shop phone number {phone} for the failed write.",
    "phone_not_allowed": "Omit the shop phone number.",
    "empty": "Give a customer-visible Vietnamese reply.",
    "foreign_script": "Use Vietnamese letters.",
    "repeat": "Avoid repeating an earlier reply.",
}


async def reply_inputs_for(db, holder, state, context):
    """Read current, scoped DB events. Never infer a successful write from a model message."""
    messages = state["messages"]
    turn_id = context.turn_id
    snapshot = await holder.current()
    live = await ProposalRepository(db).outstanding(context.user_id, thread_id=context.thread_id)
    pending = pending_view(live) if live and live.status == "pending" and live.expires_at > now_utc() else None
    snapshot = snapshot.model_copy(update={"pending": pending})
    facts = artifact_facts(current_artifacts(messages, turn_id))
    commit = state.get("booking_commit_result") or {}
    if pending and pending.id == commit.get("proposal_id"):
        facts.append(ProposalFact(proposal_id=pending.id, proposal_kind=pending.kind, at=pending.at,
                                  service_ids=pending.service_ids))
    record = await TurnLedger(db).decision_for_turn(user_id=context.user_id, thread_id=context.thread_id,
                                                    turn_id=turn_id)
    decision = record.decision if record else None
    control = state.get("booking_control_result") or {}
    if decision and control.get("decision") and control["decision"] != decision.model_dump(mode="json"):
        decision = None
    results = await build_turn_results(
        db, snapshot=snapshot, turn_facts=facts, pending_outcome=decision, turn_id=turn_id,
        turn_kind=state.get("turn_kind", "typed"), question=current_question(messages),
        previous_replies=previous_replies(messages), pending_decided=bool(decision),
        intent=state.get("booking_intent"),
    )
    return results, build_plan(results)


def _visible(state, text, *, code=False):
    kwargs = {"salon_source": "code"} if code else {}
    return {"messages": [*clean_model_output(state["messages"]), AIMessage(content=text, additional_kwargs=kwargs)],
            "structured_response": None, "jump_to": "end"}


async def rejected_reply(state, context, db, holder, codes, *, inputs=None, force_end=False):
    results, plan = inputs or await reply_inputs_for(db, holder, state, context)
    quota = state.get("run_model_call_count", 0) < settings.salon_model_calls_per_turn
    if not force_end and not state.get("guard_rewrites") and quota:
        logger.info("guard_rejected", extra={"turn_id": context.turn_id, "codes": codes})
        hint = " ".join(HINTS.get(c, HINTS["invalid_booking_outcome"]).format(phone=plan.phone or "")
                        for c in codes)
        feedback = {"rejected": codes, "hint": hint}
        pending = results.snapshot.pending
        if "ungrounded_booking_claim" in codes and pending:
            feedback["pending_proposal"] = {
                "status": "awaiting_customer_confirmation", "kind": pending.kind, "when": pending.at.spoken,
                "services": [results.services[sid].name for sid in pending.service_ids if sid in results.services],
            }
        return {"messages": [*clean_model_output(state["messages"]),
                             HumanMessage(content=json.dumps(feedback, ensure_ascii=False),
                                          additional_kwargs={GUARD_HINT_MARK: codes})],
                "guard_rewrites": 1, "structured_response": None, "jump_to": "model"}
    return _visible(state, grounded_fallback(results, plan), code=True)


class ReplyGuardMiddleware(AgentMiddleware[SalonState, SalonContext]):
    def __init__(self, db, holder):
        self.db = db
        self.holder = holder

    @hook_config(can_jump_to=["model", "end"])
    async def aafter_model(self, state, runtime):
        if waiting_for_tools(state):
            return None
        context = runtime.context
        outcome = state.get("structured_response")
        if outcome is None:
            return await rejected_reply(state, context, self.db, self.holder, ["missing_outcome"])
        inputs = await reply_inputs_for(self.db, self.holder, state, context)
        results, plan = inputs
        verdict = validate(outcome["reply"], plan, results)
        commit = state.get("booking_commit_result") or {}
        codes = list(verdict.codes)
        if commit.get("status") == "rejected":
            codes.append(commit["code"])
        elif commit.get("validation", {}).get("status") == "invalid" and not state.get("guard_rewrites"):
            codes.append("invalid_booking_evidence")
        if codes:
            return await rejected_reply(state, context, self.db, self.holder, codes, inputs=inputs)
        return _visible(state, with_taken(plan, results.address, verdict.text))
