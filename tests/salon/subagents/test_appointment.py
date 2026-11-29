import json
from datetime import timedelta
from types import SimpleNamespace

from app.agents.salon.subagents.appointment.tools import make_appointment_tools
from app.agents.salon.subagents.dispatch import RunContext
from app.agents.salon.subagents.time_tool import parse_time
from app.core.clock import now_utc, to_local
from app.services.appointment import AppointmentService
from app.services.shop import ShopService
from tests.salon.subagents import (
    a_user,
    default_hours,
    moment,
    seed_mock_catalogue,
    tomorrow_at,
)


async def test_parse_time_resolves_relative_days_and_weekdays(test_db):
    await default_hours(test_db)
    today = to_local(now_utc()).date()

    tomorrow = json.loads(await parse_time.ainvoke(
        {"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 3, "part_of_day": "chieu"}))
    expected = moment(tomorrow_at(15))
    assert tomorrow["status"] == "valid"
    assert tomorrow["iso"] == expected["iso"]
    assert tomorrow["spoken"] == expected["spoken"]

    target = today + timedelta(days=7 - today.weekday())
    next_monday = json.loads(await parse_time.ainvoke(
        {"date_kind": "relative_weekday", "weekday": 0, "week_offset": 1, "hour": 9, "part_of_day": "sang"}))
    assert next_monday["status"] == "valid"
    assert next_monday["iso"].startswith(target.isoformat())

    # Without runtime (shop_hours=None), bare hour 3 is ambiguous; with 07:00-22:00 runtime, bare hour 8 is ambiguous.
    no_runtime_ambig = json.loads(await parse_time.ainvoke(
        {"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 3}))
    assert no_runtime_ambig["status"] == "ambiguous"
    assert no_runtime_ambig["missing_fields"] == ["part_of_day"]
    assert no_runtime_ambig["date"] == (today + timedelta(days=1)).isoformat()

    await ShopService(test_db).set_hours("07:00", "22:00", [])
    rt = SimpleNamespace(context=SimpleNamespace(db=test_db, reference_datetime=to_local(now_utc()), timezone="Asia/Ho_Chi_Minh"))
    with_runtime_ambig = json.loads(await parse_time.coroutine(
        date_kind="relative_day", relative_day="tomorrow", hour=8, part_of_day="none", runtime=rt))
    assert with_runtime_ambig["status"] == "ambiguous"
    assert with_runtime_ambig["missing_fields"] == ["part_of_day"]


async def test_appointment_tools_hold_slot_and_resolve_target_use_run_context(test_db):
    await default_hours(test_db)
    await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    appt = await AppointmentService(test_db).create(user, tomorrow_at(10), None)

    ctx_book = RunContext(db=test_db, user=user, request="Book 3pm", action="validate_book", reference_datetime=to_local(now_utc()))
    tools_book = {t.name: t for t in make_appointment_tools(ctx_book)}
    held = json.loads(await tools_book["hold_slot"].ainvoke({"iso": moment(tomorrow_at(15))["iso"]}))
    assert held["held"]["iso"] == moment(tomorrow_at(15))["iso"]

    # Round 5 P2 #4 & Round 6 P2: find_free_slots uses SLOT_MINUTES=15 (not 60m duration) and nearest_slots includes 15:00 & 15:15
    off_grid_avail = json.loads(await tools_book["find_free_slots"].ainvoke({
        "day": tomorrow_at(15).date().isoformat(),
        "around": "15:10",
    }))
    assert off_grid_avail["asked_status"] == "off_grid"
    offered_hhmm = [s["iso"][11:16] for s in off_grid_avail["slots"]]
    assert "15:00" in offered_hhmm and "15:15" in offered_hhmm

    # With 60-min default duration, a busy 15:15 slot MUST report "taken" / "yours" (NEVER "off_grid")
    other = await a_user(test_db, phone="0988777666", name="Chị Ba")
    await AppointmentService(test_db).create(other, tomorrow_at(15).replace(minute=15), None)
    busy_1515 = json.loads(await tools_book["find_free_slots"].ainvoke({
        "day": tomorrow_at(15).date().isoformat(),
        "around": "15:15",
    }))
    assert busy_1515["asked_status"] == "taken"

    ctx_cancel = RunContext(db=test_db, user=user, request="Cancel", action="resolve_cancel", reference_datetime=to_local(now_utc()))
    tools_cancel = {t.name: t for t in make_appointment_tools(ctx_cancel)}
    resolved = json.loads(await tools_cancel["resolve_target"].ainvoke({}))
    assert resolved["target"]["appointment_id"] == str(appt.id)
    assert resolved["selected_by"] == "unique"
    assert resolved["applied_filters"] == []

    # Round 4 P1 #2: combined selected_iso + selected_service_id applies BOTH filters (AND)
    await AppointmentService(test_db).create(user, tomorrow_at(17), None, service_ids=["toc-goi-say"])
    gel = await AppointmentService(test_db).create(user, tomorrow_at(18), None, service_ids=["nail-son-gel"])
    mismatch = json.loads(await tools_cancel["resolve_target"].ainvoke({
        "selected_iso": moment(tomorrow_at(17))["iso"],
        "selected_service_id": "nail-son-gel",
    }))
    assert mismatch["candidates"] == [] and mismatch["target"] is None
    assert mismatch["applied_filters"] == ["iso", "service"]
    assert mismatch["selected_by"] == "iso+service"

    exact = json.loads(await tools_cancel["resolve_target"].ainvoke({
        "selected_iso": moment(tomorrow_at(18))["iso"],
        "selected_service_id": "nail-son-gel",
    }))
    assert exact["target"]["appointment_id"] == str(gel.id)
    assert exact["applied_filters"] == ["iso", "service"]
    assert exact["selected_by"] == "iso+service"
