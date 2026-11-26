from copy import deepcopy

import pytest
from langchain.agents import create_agent
from langchain.agents.structured_output import (
    StructuredOutputValidationError,
    ToolStrategy,
)
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import is_invalid_resume
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import TypeAdapter, ValidationError

from app.agents.checkpoint import make_serde
from app.agents.salon.booking import (
    ProposalInterruptResume,
    QueuedBookingRequest,
    TurnOutcomeDict,
)
from app.agents.salon.orchestrator.state import SalonState
from tests.fakes import scripted, tool_call


def _booking_outcome():
    return {
        "reply": "Em kiểm tra giờ hẹn cho chị nhé.",
        "booking": {
            "action": "apply",
            "mutations": [
                {
                    "transition": "open",
                    "kind": "book",
                    "service_wanted": True,
                    "service_action": "set",
                    "service_refs": ["svc_ab12_1"],
                    "appointment_refs": ["day_ab123_2", "hold_ab123456_123"],
                },
            ],
            "clear_reason": None,
        },
    }


async def _parse_outcome(outcome):
    agent = create_agent(
        model=scripted([tool_call("TurnOutcomeDict", outcome)]),
        response_format=ToolStrategy(TurnOutcomeDict, handle_errors=False),
    )
    result = await agent.ainvoke({"messages": [HumanMessage("Chị muốn đặt lịch.")]})
    return result["structured_response"]


async def test_outcome_roundtrips():
    expected = _booking_outcome()
    outcome = await _parse_outcome(deepcopy(expected))
    serde = make_serde()
    decoded = serde.loads_typed(serde.dumps_typed(outcome))

    assert type(outcome) is dict  # noqa: E721
    assert type(decoded) is dict  # noqa: E721
    assert decoded == expected


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("service_refs", ["service_ab12_1"]),
        ("service_refs", ["svc_Ab12_1"]),
        ("service_refs", ["svc_abc_1"]),
        ("service_refs", ["svc_abcdefghi_1"]),
        ("service_refs", ["svc_ab12_0"]),
        ("service_refs", ["svc_ab12_01"]),
        ("appointment_refs", ["hold_ab12_1_extra"]),
        ("kind", "reschedule"),
        ("transition", "update"),
        ("service_action", "remove"),
    ],
)
async def test_outcome_rejects_invalid_refs_and_enums(field, value):
    outcome = _booking_outcome()
    outcome["booking"]["mutations"][0][field] = value
    with pytest.raises(StructuredOutputValidationError):
        await _parse_outcome(outcome)


@pytest.mark.parametrize(
    "booking",
    [
        {"action": "keep", "clear_reason": "customer_paused"},
        {"action": "keep"},
        {"action": "clear", "mutations": []},
        {"action": "clear", "clear_reason": "customer_cancelled"},
        {"action": "apply", "mutations": []},
        {"action": "apply", "clear_reason": "customer_cancelled"},
        {"action": "reset"},
        {"action": "clear", "mutations": [], "clear_reason": "unknown"},
    ],
)
async def test_outcome_rejects_invalid_booking_decisions(booking):
    outcome = _booking_outcome()
    outcome["booking"].update(booking)
    with pytest.raises(StructuredOutputValidationError):
        await _parse_outcome(outcome)


@pytest.mark.parametrize(
    "mutation",
    [
        {"service_wanted": False},
        {"kind": "move", "service_wanted": False, "service_action": "clear", "service_refs": []},
        {"kind": "cancel", "service_wanted": False},
        {"appointment_refs": ["hold_ab12_1", "hold_ab12_2"]},
    ],
)
async def test_outcome_rejects_invalid_mutation_combinations(mutation):
    outcome = _booking_outcome()
    outcome["booking"]["mutations"][0].update(mutation)
    with pytest.raises(StructuredOutputValidationError):
        await _parse_outcome(outcome)


async def test_outcome_rejects_continuing_from_a_queued_request():
    outcome = _booking_outcome()
    first = outcome["booking"]["mutations"][0]
    outcome["booking"]["mutations"].append(
        {**first, "transition": "continue", "appointment_refs": ["hold_ab12_4"]}
    )
    with pytest.raises(StructuredOutputValidationError):
        await _parse_outcome(outcome)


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


def test_resume_schema():
    handled_messages = []

    def proposal_gate(state: SalonState):
        response = interrupt({"proposal_id": "proposal-1"}, response_schema=ProposalInterruptResume)
        handled_messages.append(response["client_message_id"])
        return {
            "messages": [HumanMessage(response["message"], id=response["client_message_id"])],
            "booking_control_result": {"action": response["action"]},
        }

    graph = StateGraph(SalonState)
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
        {**valid, "service_id": "nail-gel"},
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
        assert "booking_control_result" not in after.values
        assert [item.id for item in after.interrupts] == [pending.id]

    compiled.invoke(Command(resume={pending.id: valid}), config)
    after = compiled.get_state(config)
    assert after.values["messages"] == [
        existing,
        HumanMessage("Mấy giờ tiệm đóng?", id="client-1"),
    ]
    assert handled_messages == ["client-1"]
    assert after.values["booking_control_result"] == {"action": "message"}
    assert not after.interrupts
