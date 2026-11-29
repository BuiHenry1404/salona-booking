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

import app.agents.salon.booking as booking_pkg
from app.agents.checkpoint import make_serde
from app.agents.salon.booking import (
    BookingDecisionDict,
    BookingMutationDict,
    ProposalInterruptResume,
    QueuedBookingRequest,
    TurnOutcomeDict,
    contracts,
)
from app.agents.salon.orchestrator.state import SalonState
from tests.fakes import scripted, tool_call

_VIETNAMESE = set("àáảãạăắằẳẵặâấầẩẫậèéẻẽẹêếềểễệìíỉĩịòóỏõọôốồổỗộơớờởỡợùúủũụưứừửữựỳýỷỹỵđ")
_FORBIDDEN_ADDRESS = {"con", "cô", "chú", "bác"}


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
                    "service_ids": ["nail-son-gel"],
                    "time_action": "set",
                    "day": "2026-11-27",
                    "start_at": "2026-11-27T15:00:00+07:00",
                    "target_id": None,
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


async def test_move_and_cancel_outcomes_roundtrip():
    move_outcome = {
        "reply": "Em dời lịch sang 3 giờ chiều mai nhé.",
        "booking": {
            "action": "apply",
            "mutations": [
                {
                    "transition": "open",
                    "kind": "move",
                    "service_wanted": False,
                    "service_action": "keep",
                    "service_ids": [],
                    "time_action": "set",
                    "day": "2026-11-27",
                    "start_at": "2026-11-27T15:00:00+07:00",
                    "target_id": "appt-1",
                },
            ],
            "clear_reason": None,
        },
    }
    cancel_outcome = {
        "reply": "Chị xác nhận hủy lịch này nhé.",
        "booking": {
            "action": "apply",
            "mutations": [
                {
                    "transition": "open",
                    "kind": "cancel",
                    "service_wanted": False,
                    "service_action": "clear",
                    "service_ids": [],
                    "time_action": "clear",
                    "day": None,
                    "start_at": None,
                    "target_id": "appt-1",
                },
            ],
            "clear_reason": None,
        },
    }
    assert await _parse_outcome(deepcopy(move_outcome)) == move_outcome
    assert await _parse_outcome(deepcopy(cancel_outcome)) == cancel_outcome


def test_evidence_ref_removed_and_descriptions_are_pure_english():
    assert not hasattr(booking_pkg, "EvidenceRef")
    assert not hasattr(contracts, "EvidenceRef")
    assert set(BookingMutationDict.__annotations__) == {
        "transition", "kind", "service_wanted", "service_action", "service_ids",
        "time_action", "day", "start_at", "target_id",
    }

    def _collect_descriptions(node):
        if isinstance(node, dict):
            found = [node["description"]] if isinstance(node.get("description"), str) else []
            for value in node.values():
                found.extend(_collect_descriptions(value))
            return found
        if isinstance(node, list):
            return [desc for item in node for desc in _collect_descriptions(item)]
        return []

    schema = TypeAdapter(TurnOutcomeDict).json_schema()
    descriptions = _collect_descriptions(schema)
    assert len(descriptions) == 14
    for text in descriptions:
        assert text.strip()
        assert not (set(text.lower()) & _VIETNAMESE), text
        words = set("".join(ch.lower() if ch.isalpha() else " " for ch in text).split())
        assert not (words & _FORBIDDEN_ADDRESS), text
    for td in (BookingMutationDict, BookingDecisionDict, TurnOutcomeDict):
        for field_name in td.__annotations__:
            props = schema if td is TurnOutcomeDict else schema["$defs"][td.__name__]
            assert props["properties"][field_name].get("description"), (td.__name__, field_name)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("kind", "reschedule"),
        ("transition", "update"),
        ("service_action", "remove"),
        ("time_action", "remove"),
        ("day", "tomorrow"),
        ("day", "2026-02-30"),
        ("day", "20261127"),
    ],
)
async def test_outcome_rejects_invalid_enums_and_days(field, value):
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
        {"target_id": "appt-1"},
        {"service_action": "keep", "service_ids": ["nail-son-gel"]},
        {"service_action": "set", "service_ids": []},
        {"service_action": "add", "service_ids": []},
        {"service_action": "clear", "service_wanted": False, "service_ids": ["nail-son-gel"]},
        {"time_action": "keep", "start_at": "2026-11-27T15:00:00+07:00"},
        {"time_action": "clear", "start_at": "2026-11-27T15:00:00+07:00"},
        {"time_action": "set", "start_at": None},
        {"kind": "move", "service_wanted": False, "service_action": "clear", "service_ids": []},
        {"kind": "move", "service_wanted": True},
        {"kind": "cancel", "service_wanted": False},
        {
            "kind": "cancel", "service_wanted": True, "service_action": "clear", "service_ids": [],
            "time_action": "clear", "day": None, "start_at": None,
        },
        {
            "kind": "cancel", "service_wanted": False, "service_action": "keep", "service_ids": [],
            "time_action": "clear", "day": None, "start_at": None,
        },
        {
            "kind": "cancel", "service_wanted": False, "service_action": "clear", "service_ids": [],
            "time_action": "keep", "day": None, "start_at": None,
        },
        {
            "kind": "cancel", "service_wanted": False, "service_action": "clear", "service_ids": [],
            "time_action": "clear", "day": "2026-11-27", "start_at": None,
        },
        {
            "kind": "cancel", "service_wanted": False, "service_action": "clear", "service_ids": [],
            "time_action": "clear", "day": None, "start_at": "2026-11-27T15:00:00+07:00",
        },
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
        {**first, "transition": "continue", "start_at": "2026-11-27T17:00:00+07:00"}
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
