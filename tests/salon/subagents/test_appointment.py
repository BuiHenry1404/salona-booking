import json
from datetime import datetime, timedelta
from types import SimpleNamespace

from app.agents.salon.subagents.appointment.tools import make_appointment_tools
from app.agents.salon.subagents.dispatch import RunContext
from app.agents.salon.subagents.time_tool import parse_time
from app.core.clock import TZ, now_utc, to_local
from app.services.appointment import AppointmentService
from app.services.shop import ShopService
from tests.salon.subagents import (
    a_user,
    default_hours,
    moment,
    seed_mock_catalogue,
    tomorrow_at,
)


def _future_day(offset: int):
    return to_local(now_utc()).date() + timedelta(days=offset)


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
    ids = await seed_mock_catalogue(test_db)
    user = await a_user(test_db)
    appt = await AppointmentService(test_db).create(user, tomorrow_at(10), None)

    ctx_book = RunContext(db=test_db, user=user, request="Book 3pm", reference_datetime=to_local(now_utc()))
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

    ctx_cancel = RunContext(db=test_db, user=user, request="Cancel", reference_datetime=to_local(now_utc()))
    tools_cancel = {t.name: t for t in make_appointment_tools(ctx_cancel)}
    resolved = json.loads(await tools_cancel["resolve_target"].ainvoke({}))
    assert resolved["target"]["appointment_id"] == str(appt.id)
    assert resolved["selected_by"] == "unique"
    assert resolved["applied_filters"] == []

    # Round 4 P1 #2: combined selected_iso + selected_service_id applies BOTH filters (AND)
    await AppointmentService(test_db).create(user, tomorrow_at(17), None, service_ids=[ids["Gội sấy"]])
    gel = await AppointmentService(test_db).create(user, tomorrow_at(18), None, service_ids=[ids["Sơn gel"]])
    mismatch = json.loads(await tools_cancel["resolve_target"].ainvoke({
        "selected_iso": moment(tomorrow_at(17))["iso"],
        "selected_service_id": ids["Sơn gel"],
    }))
    assert mismatch["candidates"] == [] and mismatch["target"] is None
    assert mismatch["applied_filters"] == ["iso", "service"]
    assert mismatch["selected_by"] == "iso+service"

    exact = json.loads(await tools_cancel["resolve_target"].ainvoke({
        "selected_iso": moment(tomorrow_at(18))["iso"],
        "selected_service_id": ids["Sơn gel"],
    }))
    assert exact["target"]["appointment_id"] == str(gel.id)
    assert exact["applied_filters"] == ["iso", "service"]
    assert exact["selected_by"] == "iso+service"


async def test_resolve_target_service_query_and_selected_day(test_db):
    await default_hours(test_db)
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    appts = AppointmentService(test_db)
    ref = to_local(now_utc())
    d1, d2 = _future_day(2), _future_day(5)
    a_gel = await appts.create(user, datetime(d1.year, d1.month, d1.day, 17, 0, tzinfo=TZ), None, service_ids=[ids["Sơn gel"]])
    a_d2 = await appts.create(user, datetime(d2.year, d2.month, d2.day, 10, 0, tzinfo=TZ), None, service_ids=[ids["Gội sấy"]])

    ctx = RunContext(db=test_db, user=user, request="test", reference_datetime=ref, today=ref.date())
    tools = {t.name: t for t in make_appointment_tools(ctx)}

    # Multi-hit catalog query ("sơn" -> Sơn thường + Sơn gel) intersects with upcoming bookings
    res_multi = json.loads(await tools["resolve_target"].ainvoke({"service_query": "sơn"}))
    assert res_multi["target"]["appointment_id"] == str(a_gel.id)
    assert "service_query" in res_multi["applied_filters"]
    assert {m["id"] for m in res_multi["service_matches"]} == {ids["Sơn thường"], ids["Sơn gel"]}

    # Exact service_query intersects catalog matches with upcoming bookings
    res = json.loads(await tools["resolve_target"].ainvoke({"service_query": "sơn gel"}))
    assert res["target"]["appointment_id"] == str(a_gel.id)
    assert "service_query" in res["applied_filters"]
    assert res["service_matches"]
    assert res["service_query_unmatched"] is False

    # Blank service_query normalizes to no filter
    res_blank = json.loads(await tools["resolve_target"].ainvoke({"service_query": "   "}))
    assert res_blank["target"] is None
    assert res_blank["applied_filters"] == []
    assert res_blank["selected_by"] is None
    assert res_blank["service_matches"] is None
    assert res_blank["service_query_unmatched"] is False
    assert len(res_blank["candidates"]) == 2

    # selected_service_id ignores service_query so service_query_unmatched stays False
    res_sid = json.loads(await tools["resolve_target"].ainvoke({
        "selected_service_id": ids["Sơn gel"],
        "service_query": "massage chân",
    }))
    assert res_sid["target"]["appointment_id"] == str(a_gel.id)
    assert res_sid["service_query_unmatched"] is False

    # Unknown service_query returns empty results (never falls back to unique)
    res_none = json.loads(await tools["resolve_target"].ainvoke({"service_query": "massage chân"}))
    assert res_none["target"] is None
    assert res_none["candidates"] == []
    assert res_none["service_matches"] == []
    assert res_none["service_query_unmatched"] is True

    # Even with a single upcoming booking, zero catalog matches must NOT fall back to unique
    solo_user = await a_user(test_db, phone="0909000111", name="Chị Tư")
    await appts.create(solo_user, datetime(d1.year, d1.month, d1.day, 11, 0, tzinfo=TZ), None, service_ids=[ids["Sơn gel"]])
    solo_tools = {t.name: t for t in make_appointment_tools(RunContext(db=test_db, user=solo_user, request="test", reference_datetime=ref, today=ref.date()))}
    solo_none = json.loads(await solo_tools["resolve_target"].ainvoke({"service_query": "massage chân"}))
    assert solo_none["target"] is None
    assert solo_none["candidates"] == []
    assert solo_none["service_matches"] == []
    assert solo_none["selected_by"] == "service_query"
    assert solo_none["service_query_unmatched"] is True

    # selected_day matches day-2 booking
    res_day = json.loads(await tools["resolve_target"].ainvoke({"selected_day": d2.isoformat()}))
    assert res_day["target"]["appointment_id"] == str(a_d2.id)
    assert res_day["applied_filters"] == ["day"]

    # selected_iso takes precedence over selected_day
    res_prec = json.loads(await tools["resolve_target"].ainvoke({
        "selected_iso": datetime(d1.year, d1.month, d1.day, 17, 0, tzinfo=TZ).isoformat(),
        "selected_day": d2.isoformat(),
    }))
    assert res_prec["target"]["appointment_id"] == str(a_gel.id)
    assert res_prec["applied_filters"] == ["iso"]


async def test_hold_slot_no_action_gate_and_yours_note(test_db):
    await default_hours(test_db)
    user = await a_user(test_db)
    ids = await seed_mock_catalogue(test_db)
    appts = AppointmentService(test_db)
    ref = to_local(now_utc())
    d1 = _future_day(2)
    a1 = await appts.create(user, datetime(d1.year, d1.month, d1.day, 15, 0, tzinfo=TZ), None, service_ids=[ids["Sơn gel"]])
    a2 = await appts.create(user, datetime(d1.year, d1.month, d1.day, 17, 0, tzinfo=TZ), None, service_ids=[ids["Cắt tóc nữ"]])

    ctx = RunContext(db=test_db, user=user, request="test", reference_datetime=ref, today=ref.date())
    tools = {t.name: t for t in make_appointment_tools(ctx)}

    # Free slot succeeds without any action field
    ok = json.loads(await tools["hold_slot"].ainvoke({
        "iso": datetime(d1.year, d1.month, d1.day, 14, 0, tzinfo=TZ).isoformat(),
    }))
    assert ok["held"]["iso"].startswith(f"{d1.isoformat()}T14:00:00")

    # Blocked by customer's own booking returns blocked_by_own_appointment + note + availability.yours
    blocked = json.loads(await tools["hold_slot"].ainvoke({
        "iso": datetime(d1.year, d1.month, d1.day, 15, 0, tzinfo=TZ).isoformat(),
        "replaces_appointment_id": str(a2.id),
    }))
    assert blocked["error"] == "slot_unavailable"
    assert blocked["blocked_by_own_appointment"] is True
    assert "propose_cancel" in blocked["note"]
    assert blocked["availability"]["asked_status"] == "yours"
    assert blocked["availability"]["yours"]["id"] == str(a1.id)
