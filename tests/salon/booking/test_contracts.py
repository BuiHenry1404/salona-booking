import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import is_invalid_resume
from langgraph.graph import END, START, StateGraph, add_messages
from langgraph.types import Command, interrupt
from pydantic import TypeAdapter, ValidationError

import app.agents.salon.booking as booking_pkg
from app.agents.checkpoint import make_serde
from app.agents.salon.booking import (
    ProposalInterruptResume,
    QueuedBookingRequest,
    RetimeRevision,
    contracts,
)
from app.agents.salon.orchestrator.state import SalonGraphState, SalonState


def test_removed_structured_outcome_contracts_are_absent():
    for removed in ("TurnOutcomeDict", "BookingMutationDict", "BookingDecisionDict", "EvidenceRef", "VerifyRoute"):
        assert not hasattr(booking_pkg, removed), removed
        assert not hasattr(contracts, removed), removed


def test_queued_request_keeps_turn_ids_through_checkpoint():
    queued = {
        "intent_id": "request-2",
        "kind": "move",
        "service_ids": [],
        "service_wanted": False,
        "day": None,
        "held": None,
        "target_id": "appointment-3",
        "previous_at": {"iso": "2026-11-27T15:00:00+07:00", "spoken": "3 giờ chiều mai"},
        "asks": ["day", "time"],
        "opened_turn_id": "turn-1",
        "progress_turn_id": "turn-2",
        "expires_at": "2026-11-26T16:00:00+07:00",
    }
    valid = TypeAdapter(QueuedBookingRequest).validate_python(queued)
    serde = make_serde()
    decoded = serde.loads_typed(serde.dumps_typed(valid))

    assert type(decoded) is dict  # noqa: E721
    assert decoded == queued


def test_retime_revision_roundtrips_through_checkpoint():
    rev = {
        "kind": "move",
        "day": "2026-11-27",
        "day_spoken": "Thứ Sáu 27/11",
        "service_ids": ["65f1a0000000000000000001"],
        "target_id": "appointment-3",
        "previous_at": {"iso": "2026-11-27T15:00:00+07:00", "spoken": "3 giờ chiều mai"},
        "next_requests": [],
        "source_proposal_id": "prop-1",
        "expires_at": "2026-11-26T16:00:00+07:00",
    }
    valid = TypeAdapter(RetimeRevision).validate_python(rev)
    serde = make_serde()
    decoded = serde.loads_typed(serde.dumps_typed(valid))

    assert type(decoded) is dict  # noqa: E721
    assert decoded == rev


def test_resume_schema():
    handled_messages = []

    def proposal_gate(state: SalonGraphState):
        response = interrupt({"proposal_id": "proposal-1"}, response_schema=ProposalInterruptResume)
        handled_messages.append(response["client_message_id"])
        return {
            "messages": add_messages(
                state.get("messages", []),
                [HumanMessage(response["message"], id=response["client_message_id"])],
            ),
            "decision_status": "decided",
        }

    graph = StateGraph(SalonGraphState)
    graph.add_node("proposal_gate", proposal_gate)
    graph.add_edge(START, "proposal_gate")
    graph.add_edge("proposal_gate", END)
    compiled = graph.compile(checkpointer=InMemorySaver(serde=make_serde()))
    config = {"configurable": {"thread_id": "proposal-resume"}}

    existing = HumanMessage("Chị muốn đặt lịch.", id="prior-message")
    compiled.invoke({"messages": [existing]}, config)
    before = compiled.get_state(config)
    (pending,) = before.interrupts
    assert pending.response_schema["additionalProperties"] is False
    assert set(pending.response_schema["required"]) == {"action", "client_message_id"}

    valid = {"action": "message", "client_message_id": "client-1", "message": "  Mấy giờ tiệm đóng?  "}
    invalid = [
        {"action": "message", "message": valid["message"]},
        {"action": "message", "client_message_id": "client-1"},
        {**valid, "message": "   "},
        {**valid, "proposal_id": "proposal-2"},
        {**valid, "target_id": "appointment-2"},
        {**valid, "service_id": "65f1a0000000000000000001"},
        {**valid, "iso": "2026-11-27T15:00:00+07:00"},
        {**valid, "price": 180000},
    ]
    for payload in invalid:
        with pytest.raises(ValidationError) as exc_info:
            compiled.invoke(Command(resume={pending.id: payload}), config)
        assert is_invalid_resume(exc_info.value)
        after = compiled.get_state(config)
        assert handled_messages == []
        assert after.values["messages"] == [existing]
        assert "decision_status" not in after.values
        assert [item.id for item in after.interrupts] == [pending.id]

    compiled.invoke(Command(resume={pending.id: valid}), config)
    after = compiled.get_state(config)
    assert after.values["messages"] == [
        existing,
        HumanMessage("Mấy giờ tiệm đóng?", id="client-1"),
    ]
    assert handled_messages == ["client-1"]
    assert after.values["decision_status"] == "decided"
    assert not after.interrupts


def test_salon_state_removes_duplicated_booking_fields_and_roundtrips():
    for removed in (
        "booking_intent",
        "booking_committed_turn_id",
        "booking_commit_result",
        "booking_control_result",
        "pending_outcome",
        "retime_revision",
        "pending_decided",
        "verify_retries",
        "verify_route",
    ):
        assert removed not in SalonState.__annotations__
        assert removed not in SalonGraphState.__annotations__

    sample = {
        "turn_id": "turn-1",
        "turn_kind": "typed",
        "dropped_notices": [],
        "dropped_proposal_ids": [],
        "dropped_retime_proposal_ids": [],
        "decision_status": "decided",
        "entry_route": "orchestrator",
        "decision_route": "prepare_approval",
        "proposal_interrupt_payload": {
            "type": "booking_proposal",
            "proposal_id": "prop-1",
            "kind": "book",
            "expires_at": "2026-12-13T10:00:00+07:00",
            "actions": [{"action": "approve", "label": "Đồng ý"}],
            "summary": "Đặt lịch 10:00",
        },
    }
    serde = make_serde()
    assert serde.loads_typed(serde.dumps_typed(sample)) == sample
