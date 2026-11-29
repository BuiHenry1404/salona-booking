"""Contract tests for typed specialist actions, parse_time v2.8, and guard artifact projection."""
import asyncio
import json
from datetime import timedelta

import pytest
from langchain_core.messages import HumanMessage

from app.agents.salon.guard.results import artifact_facts, current_artifacts
from app.agents.salon.subagents import dispatch
from app.agents.salon.subagents.appointment.agent import APPOINTMENT
from app.agents.salon.subagents.dispatch import run_subagent
from app.agents.salon.subagents.service.agent import SERVICE
from app.services.appointment import AppointmentService
from app.services.shop import ShopService
from tests.fakes import scripted, tool_call, tool_calls
from tests.salon.subagents import (
    a_runtime,
    a_user,
    default_hours,
    result,
    seed_services,
    tomorrow_at,
    use_model,
)


async def invoke(
    db,
    user,
    spec,
    request,
    model,
    monkeypatch,
    question="",
    *,
    action=None,
    purpose=None,
    known_day=None,
):
    use_model(monkeypatch, model)
    message = await run_subagent(
        spec,
        request=request,
        runtime=a_runtime(user, question=question),
        db=db,
        user=user,
        action=action,
        purpose=purpose,
        known_day=known_day,
    )
    assert len([m for m in model.calls[0] if isinstance(m, HumanMessage)]) == 1
    assert "evidence" not in message.artifact
    assert "evidence" not in json.loads(message.content)
    return message


async def test_parallel_results_are_independent(test_db, monkeypatch):
    await seed_services(test_db)
    user = await a_user(test_db)
    models = [scripted([tool_call("list_services", {}), result(status="ok", summary="invented-id")])
              for _ in range(2)]
    pending = iter(models)
    monkeypatch.setattr(dispatch, "build_chat_model", lambda **kw: next(pending))
    first, second = await asyncio.gather(*(
        run_subagent(SERVICE, request="List services", runtime=a_runtime(user), db=test_db,
                     user=user, purpose="catalog", operation_id=op)
        for op in ("op1", "op2")
    ))
    for model in models:
        assert len([m for m in model.calls[0] if isinstance(m, HumanMessage)]) == 1
    assert first.artifact["operation_id"] == "op1"
    assert second.artifact["operation_id"] == "op2"
    for message in (first, second):
        assert "evidence" not in message.artifact
        assert len(message.artifact["results"][0]["result"]["services"]) == 4
        assert "invented-id" not in json.dumps(message.artifact)


@pytest.mark.parametrize("action", ["check_availability", "list_appointments", "resolve_cancel", None])
async def test_non_booking_actions_reject_hold_slot(test_db, monkeypatch, action):
    await default_hours(test_db)
    user = await a_user(test_db)
    at = tomorrow_at(10)
    model = scripted([tool_call("hold_slot", {"iso": at.isoformat()}), result(status="ok")])
    msg = await invoke(
        test_db, user, APPOINTMENT, "Check availability", model, monkeypatch,
        question="Ngày mai 10 giờ sáng còn trống không?", action=action,
    )
    payload = json.loads(msg.content)
    assert payload["errors"] == [{"error": "explicit_hold_required"}]
    assert msg.artifact["results"] == []


async def test_validate_book_allows_hold_slot_on_natural_vietnamese(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    at = tomorrow_at(16)
    model = scripted([tool_call("hold_slot", {"iso": at.isoformat()}), result(status="ok")])
    msg = await invoke(
        test_db, user, APPOINTMENT, "Validate booking slot", model, monkeypatch,
        question="Thôi đổi sang 4 giờ chiều mai đi em", action="validate_book",
    )
    assert msg.status == "success"
    assert msg.artifact["action"] == "validate_book"
    assert [entry["result"]["held"]["iso"] for entry in msg.artifact["results"]] == [at.isoformat()]


@pytest.mark.parametrize("action", ["validate_book", "check_availability", "list_appointments", None])
async def test_non_target_actions_reject_resolve_target(test_db, monkeypatch, action):
    await default_hours(test_db)
    user = await a_user(test_db)
    await AppointmentService(test_db).create(user, tomorrow_at(10), None)
    model = scripted([tool_call("resolve_target", {}), result(status="ok")])
    msg = await invoke(
        test_db, user, APPOINTMENT, "Book appointment", model, monkeypatch,
        question="Đặt lịch 10 giờ sáng mai", action=action,
    )
    assert json.loads(msg.content)["errors"] == [{"error": "target_not_requested"}]
    assert msg.artifact["results"] == []


@pytest.mark.parametrize("action", ["validate_move", "resolve_cancel"])
async def test_target_actions_allow_resolve_target_and_return_all_upcoming_on_zero_matches(
    test_db, monkeypatch, action,
):
    await default_hours(test_db)
    user = await a_user(test_db)
    other = await a_user(test_db, phone="0987654321")
    appointments = AppointmentService(test_db)
    foreign = await appointments.create(other, tomorrow_at(8), None)
    first = await appointments.create(user, tomorrow_at(10), None)
    second = await appointments.create(user, tomorrow_at(13), None)

    historical = await appointments.create(user, tomorrow_at(16), None)
    await test_db.appointments.update_one(
        {"_id": historical.id},
        {"$set": {"start_at": tomorrow_at(16) - timedelta(days=4)}},
    )

    model = scripted([
        tool_call("resolve_target", {"selected_iso": foreign.start_at.isoformat()}),
        result(status="ok"),
    ])
    msg = await invoke(
        test_db, user, APPOINTMENT, "Resolve target", model, monkeypatch,
        question="Lịch 8 giờ sáng mai", action=action,
    )
    resolved = msg.artifact["results"][0]["result"]
    assert resolved["candidates"] == []
    assert resolved["target"] is None
    assert [row["appointment_id"] for row in resolved["all_upcoming"]] == [str(first.id), str(second.id)]

    facts = artifact_facts(current_artifacts([msg], msg.artifact["turn_id"]))
    assert [f.moment.iso for f in facts if f.kind == "time" and f.role == "appointment"] == [
        tomorrow_at(10).isoformat(),
        tomorrow_at(13).isoformat(),
    ]


async def test_hold_slot_on_own_slot_requires_replaces_appointment_id(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    own = await AppointmentService(test_db).create(user, tomorrow_at(15), None)
    at = tomorrow_at(15, 15)

    without_replace = await invoke(
        test_db, user, APPOINTMENT, "Validate move",
        scripted([
            tool_call("hold_slot", {"iso": at.isoformat()}),
            result(status="failed", error_code="slot_unavailable"),
        ]),
        monkeypatch, question="Dời sang 3 giờ 15 chiều mai", action="validate_move",
    )
    assert without_replace.status == "success"
    err = json.loads(without_replace.content)["errors"][0]
    assert err["error"] == "slot_unavailable"
    assert err["availability"]["asked_status"] == "yours"
    assert err["availability"]["yours"]["id"] == str(own.id)
    assert without_replace.artifact["results"][0]["source_tool"] == "find_free_slots"

    with_replace = await invoke(
        test_db, user, APPOINTMENT, "Validate move",
        scripted([
            tool_call("hold_slot", {"iso": at.isoformat(), "replaces_appointment_id": str(own.id)}),
            result(status="ok"),
        ]),
        monkeypatch, question="Dời sang 3 giờ 15 chiều mai", action="validate_move",
    )
    held = with_replace.artifact["results"][0]["result"]["held"]
    assert held["iso"] == at.isoformat()
    assert held["replaces_appointment_id"] == str(own.id)


async def test_hold_slot_on_taken_slot_preserves_availability_for_guard_results(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    other = await a_user(test_db, phone="0987654321")
    taken = tomorrow_at(10)
    await AppointmentService(test_db).create(other, taken, None)

    model = scripted([
        tool_call("hold_slot", {"iso": taken.isoformat()}),
        result(status="failed", error_code="slot_unavailable", summary="Slot is taken"),
    ])
    msg = await invoke(
        test_db, user, APPOINTMENT, "Validate booking slot", model, monkeypatch,
        question="Đặt ngày mai 10 giờ sáng", action="validate_book",
    )
    assert msg.status == "success"
    assert [entry["source_tool"] for entry in msg.artifact["results"]] == ["find_free_slots"]

    facts = artifact_facts(current_artifacts([msg], msg.artifact["turn_id"]))
    taken_moments = [f.moment.iso for f in facts if f.kind == "time" and f.role == "taken"]
    free_moments = [f.moment.iso for f in facts if f.kind == "time" and f.role == "free"]
    assert taken_moments == [taken.isoformat()]
    assert free_moments and taken.isoformat() not in free_moments


async def test_parse_time_context_day_approximate_and_bare_hour_disambiguation(test_db, monkeypatch):
    await default_hours(test_db)
    user = await a_user(test_db)
    known = tomorrow_at(15).date()

    # Inherits known_day when date_kind="none" and allow_context_date=True (appointment with known_day).
    inherited = await invoke(
        test_db, user, APPOINTMENT, "Check availability",
        scripted([tool_call("parse_time", {"hour": 3}), result(status="ok")]),
        monkeypatch, question="3 giờ", action="check_availability", known_day=known,
    )
    parsed_inherited = inherited.artifact["results"][0]["result"]
    assert parsed_inherited["status"] == "valid"
    assert parsed_inherited["iso"] == tomorrow_at(15).isoformat()
    facts = artifact_facts(current_artifacts([inherited], inherited.artifact["turn_id"]))
    assert [f.moment.iso for f in facts if f.kind == "time" and f.role == "asked"] == [tomorrow_at(15).isoformat()]

    # Without known_day, date_kind="none" cannot guess the date.
    no_day = await invoke(
        test_db, user, APPOINTMENT, "Check availability",
        scripted([tool_call("parse_time", {"hour": 3}), result(status="need_info",
                  question_fields=["date"], question_text="Which day?")]),
        monkeypatch, question="3 giờ", action="check_availability",
    )
    parsed_no_day = no_day.artifact["results"][0]["result"]
    assert parsed_no_day["status"] == "incomplete"
    assert parsed_no_day["missing_fields"] == ["day"]

    # approximate=True returns needs_confirmation with iso=None and emits no asked TimeFact.
    approx = await invoke(
        test_db, user, APPOINTMENT, "Check availability",
        scripted([
            tool_call("parse_time", {"date_kind": "relative_day", "relative_day": "tomorrow",
                                       "hour": 3, "part_of_day": "chieu", "approximate": True}),
            result(status="need_info", question_fields=["time"], question_text="Exact time?"),
        ]),
        monkeypatch, question="Khoảng 3 giờ chiều mai", action="check_availability",
    )
    parsed_approx = approx.artifact["results"][0]["result"]
    assert parsed_approx["status"] == "needs_confirmation"
    assert parsed_approx["iso"] is None
    assert artifact_facts(current_artifacts([approx], approx.artifact["turn_id"])) == []

    # Bare hour disambiguates via open_time..close_time.
    await ShopService(test_db).set_hours("01:00", "12:00", [])
    morning_only = await invoke(
        test_db, user, APPOINTMENT, "Check availability",
        scripted([tool_call("parse_time", {"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 3}),
                  result(status="ok")]),
        monkeypatch, question="Ngày mai 3 giờ", action="check_availability",
    )
    assert morning_only.artifact["results"][0]["result"]["iso"] == tomorrow_at(3).isoformat()

    await ShopService(test_db).set_hours("02:00", "16:00", [])
    both_windows = await invoke(
        test_db, user, APPOINTMENT, "Check availability",
        scripted([tool_call("parse_time", {"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 3}),
                  result(status="need_info", question_fields=["part_of_day"], question_text="Morning or afternoon?")]),
        monkeypatch, question="Ngày mai 3 giờ", action="check_availability",
    )
    parsed_both = both_windows.artifact["results"][0]["result"]
    assert parsed_both["status"] == "ambiguous"
    assert parsed_both["missing_fields"] == ["part_of_day"]
