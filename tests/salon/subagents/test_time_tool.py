"""Unit tests for pure-Python parse_time (TemporalExtraction 1A -> ParseTimeOutput JSON v2.1)."""
from __future__ import annotations

import json
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.agents.salon.subagents.time_tool import (
    ParseTimeOutput,
    TemporalExtraction,
    evaluate_parse_time,
    parse_time,
)
from app.core.clock import TZ
from app.models.shop import ShopHours
from app.services.shop import ShopService

REF = datetime(2026, 11, 29, 13, 25, tzinfo=TZ)  # Sunday (weekday=6)
HOURS_8_19 = ShopHours(open_time="08:00", close_time="19:00", closed_days=[])
HOURS_8_19_CLOSED_SUN = ShopHours(open_time="08:00", close_time="19:00", closed_days=[0])
HOURS_7_22 = ShopHours(open_time="07:00", close_time="22:00", closed_days=[])


def _eval(ext: dict, *, ref=REF, context_date=None, allow_context_date=False, shop_hours=HOURS_8_19) -> ParseTimeOutput:
    return evaluate_parse_time(
        TemporalExtraction(**ext),
        reference_datetime=ref,
        context_date=context_date,
        allow_context_date=allow_context_date,
        shop_hours=shop_hours,
    )


def test_relative_day_tomorrow_and_day_after_tomorrow():
    out = _eval({"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 4, "part_of_day": "chieu"})
    assert out.status == "valid"
    assert out.date == "2026-11-30"
    assert out.time == "16:00"
    assert out.iso == "2026-11-30T16:00:00+07:00"
    assert out.spoken and "30/11" in out.spoken
    assert out.missing_fields == []
    assert out.reason is None

    after = _eval({"date_kind": "relative_day", "relative_day": "day_after_tomorrow", "hour": 9, "part_of_day": "sang"})
    assert after.status == "valid"
    assert after.date == "2026-12-01"
    assert after.time == "09:00"


def test_weekday_picks_nearest_upcoming_without_asking_week():
    mon = _eval({"date_kind": "weekday", "weekday": 0, "hour": 10, "part_of_day": "sang"})
    assert mon.status == "valid" and mon.date == "2026-11-30" and mon.time == "10:00"

    sun_afternoon = _eval({"date_kind": "weekday", "weekday": 6, "hour": 4, "part_of_day": "chieu"})
    assert sun_afternoon.status == "valid" and sun_afternoon.date == "2026-11-29" and sun_afternoon.time == "16:00"

    sun_past = _eval({"date_kind": "weekday", "weekday": 6, "hour": 9, "part_of_day": "sang"})
    assert sun_past.status == "ambiguous"
    assert sun_past.date is None
    assert sun_past.time == "09:00"
    assert sun_past.iso is None
    assert sun_past.missing_fields == ["week"]
    assert sun_past.reason == "ambiguous_week"


def test_relative_weekday_this_week_and_next_week():
    thu = datetime(2026, 11, 26, 10, 0, tzinfo=TZ)
    next_mon = _eval({"date_kind": "relative_weekday", "weekday": 0, "week_offset": 1, "hour": 9, "part_of_day": "sang"}, ref=thu)
    assert next_mon.status == "valid" and next_mon.date == "2026-11-30"

    this_fri = _eval({"date_kind": "relative_weekday", "weekday": 4, "week_offset": 0, "hour": 15}, ref=thu)
    assert this_fri.status == "valid" and this_fri.date == "2026-11-27" and this_fri.time == "15:00"

    this_mon_past = _eval({"date_kind": "relative_weekday", "weekday": 0, "week_offset": 0, "hour": 9, "part_of_day": "sang"}, ref=thu)
    assert this_mon_past.status == "invalid" and this_mon_past.reason == "time_passed"


def test_exact_date_and_year_rollover_and_invalid_calendar_date():
    dec_ref = datetime(2026, 12, 28, 10, 0, tzinfo=TZ)
    jan5 = _eval({"date_kind": "exact_date", "day_of_month": 5, "month": 1, "hour": 10, "part_of_day": "sang"}, ref=dec_ref)
    assert jan5.status == "valid" and jan5.date == "2027-01-05"

    nov1 = _eval({"date_kind": "exact_date", "day_of_month": 1, "month": 11, "hour": 10, "part_of_day": "sang"}, ref=REF)
    assert nov1.status == "invalid" and nov1.reason == "time_passed"

    feb30 = _eval({"date_kind": "exact_date", "day_of_month": 30, "month": 2, "hour": 10, "part_of_day": "sang"})
    assert feb30.status == "invalid" and feb30.reason == "invalid_date"

    feb29_rollover = _eval(
        {"date_kind": "exact_date", "day_of_month": 29, "month": 2, "hour": 10, "part_of_day": "sang"},
        ref=dec_ref.replace(year=2027),
    )
    assert feb29_rollover.status == "valid" and feb29_rollover.date == "2028-02-29"

    feb29_non_leap = _eval(
        {"date_kind": "exact_date", "day_of_month": 29, "month": 2, "hour": 10, "part_of_day": "sang"},
        ref=dec_ref,
    )
    assert feb29_non_leap.status == "invalid" and feb29_non_leap.reason == "invalid_date"

    feb29_too_far = _eval(
        {"date_kind": "exact_date", "day_of_month": 29, "month": 2, "hour": 10, "part_of_day": "sang"},
        ref=datetime(2027, 1, 15, 10, 0, tzinfo=TZ),
    )
    assert feb29_too_far.status == "invalid" and feb29_too_far.reason == "too_far"

    feb29_explicit_bad = _eval(
        {"date_kind": "exact_date", "day_of_month": 29, "month": 2, "year": 2027, "hour": 10, "part_of_day": "sang"},
        ref=dec_ref.replace(year=2027),
    )
    assert feb29_explicit_bad.status == "invalid" and feb29_explicit_bad.reason == "invalid_date"


def test_conflicting_date_fields_rejected():
    assert _eval({"date_kind": "relative_day", "relative_day": "tomorrow", "weekday": 0, "hour": 15}).reason == "conflicting_date_fields"
    assert _eval({"date_kind": "relative_day", "hour": 15}).reason == "conflicting_date_fields"
    assert _eval({"date_kind": "none", "relative_day": "today", "hour": 15}).reason == "conflicting_date_fields"


def test_part_of_day_trua_and_bare_hour_disambiguation():
    trua11 = _eval({"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 11, "part_of_day": "trua"})
    assert trua11.status == "valid" and trua11.time == "11:00"

    bare3 = _eval({"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 3, "part_of_day": "none"})
    assert bare3.status == "valid" and bare3.time == "15:00"

    # Bare hour checks open_time..close_time independently of closed_days
    bare3_closed = _eval(
        {"date_kind": "relative_day", "relative_day": "today", "hour": 3, "part_of_day": "none"},
        shop_hours=HOURS_8_19_CLOSED_SUN,
    )
    assert bare3_closed.status == "valid" and bare3_closed.time == "15:00"

    bare8_ambig = _eval(
        {"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 8, "part_of_day": "none"},
        shop_hours=HOURS_7_22,
    )
    assert bare8_ambig.status == "ambiguous"
    assert bare8_ambig.date == "2026-11-30"
    assert bare8_ambig.time is None
    assert bare8_ambig.iso is None
    assert bare8_ambig.missing_fields == ["part_of_day"]
    assert bare8_ambig.reason == "ambiguous_meridiem"


def test_approximate_returns_needs_confirmation_with_null_iso():
    approx = _eval({
        "date_kind": "relative_day", "relative_day": "tomorrow",
        "hour": 3, "part_of_day": "chieu", "approximate": True,
    })
    assert approx.status == "needs_confirmation"
    assert approx.date == "2026-11-30"
    assert approx.time == "15:00"
    assert approx.iso is None
    assert approx.spoken and "30/11" in approx.spoken
    assert approx.reason == "approximate_time"
    assert approx.missing_fields == []


def test_incomplete_and_context_date_and_is_now_and_too_far():
    only_day = _eval({"date_kind": "relative_day", "relative_day": "tomorrow"})
    assert only_day.status == "incomplete" and only_day.date == "2026-11-30" and only_day.missing_fields == ["time"]

    only_time = _eval({"date_kind": "none", "hour": 16})
    assert only_time.status == "incomplete" and only_time.date is None and only_time.time == "16:00" and only_time.missing_fields == ["day"]

    with_ctx = _eval({"date_kind": "none", "hour": 16}, context_date=date(2026, 11, 30), allow_context_date=True)
    assert with_ctx.status == "valid" and with_ctx.iso == "2026-11-30T16:00:00+07:00"

    empty = _eval({"date_kind": "none"})
    assert empty.status == "incomplete" and empty.missing_fields == ["day", "time"]

    now_out = _eval({"is_now": True})
    assert now_out.status == "valid" and now_out.iso is not None

    now_approx = _eval({"is_now": True, "approximate": True})
    assert now_approx.status == "needs_confirmation" and now_approx.iso is None and now_approx.reason == "approximate_time"

    now_conflict = _eval({"is_now": True, "date_kind": "relative_day", "relative_day": "tomorrow", "hour": 15})
    assert now_conflict.status == "invalid" and now_conflict.reason == "conflicting_date_fields"

    now_target = _eval({"is_now": True, "purpose": "target_booking"})
    assert now_target.status == "invalid" and now_target.reason == "invalid_time"

    # In-progress slot snapping ONLY applies to booking_slot, NEVER target_booking or inquiry (#2)
    ref_1320 = datetime(2026, 11, 29, 13, 20, tzinfo=TZ)
    cancel_1315 = _eval({"date_kind": "relative_day", "relative_day": "today", "hour": 13, "minute": 15, "purpose": "target_booking"}, ref=ref_1320)
    assert cancel_1315.status == "invalid" and cancel_1315.reason == "time_passed" and cancel_1315.iso is None
    book_1315 = _eval({"date_kind": "relative_day", "relative_day": "today", "hour": 13, "minute": 15, "purpose": "booking_slot"}, ref=ref_1320)
    assert book_1315.status == "valid" and book_1315.time == "13:30"

    # Off-grid 15-minute slot returns invalid / off_grid ONLY for booking_slot (checked BEFORE in-progress snap!) (Round 4 P2 #3 & Round 5 P2 #4)
    off_grid_book = _eval({"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 15, "minute": 10, "purpose": "booking_slot"})
    assert off_grid_book.status == "invalid" and off_grid_book.reason == "off_grid" and off_grid_book.date == "2026-11-30" and off_grid_book.time == "15:10" and off_grid_book.iso is None
    off_grid_in_window = _eval({"date_kind": "relative_day", "relative_day": "today", "hour": 13, "minute": 12, "purpose": "booking_slot"}, ref=ref_1320)
    assert off_grid_in_window.status == "invalid" and off_grid_in_window.reason == "off_grid" and off_grid_in_window.time == "13:12" and off_grid_in_window.iso is None
    off_grid_inq = _eval({"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 15, "minute": 10, "purpose": "inquiry"})
    assert off_grid_inq.status == "valid" and off_grid_inq.time == "15:10" and off_grid_inq.iso == "2026-11-30T15:10:00+07:00"

    # is_now for inquiry keeps exact turn time 13:20 (does NOT round up to 13:30) (Round 4 P2 #3)
    now_inq = _eval({"is_now": True, "purpose": "inquiry"}, ref=ref_1320)
    assert now_inq.status == "valid" and now_inq.time == "13:20" and now_inq.iso == "2026-11-29T13:20:00+07:00"
    now_book = _eval({"is_now": True, "purpose": "booking_slot"}, ref=ref_1320)
    assert now_book.status == "valid" and now_book.time == "13:30"

    too_far = _eval({"date_kind": "exact_date", "day_of_month": 1, "month": 6, "year": 2027, "hour": 10, "part_of_day": "sang"})
    assert too_far.status == "invalid" and too_far.reason == "too_far"


async def test_parse_time_tool_reads_runtime_context(test_db):
    await ShopService(test_db).set_hours("08:00", "19:00", [])
    ctx = SimpleNamespace(
        db=test_db,
        reference_datetime=REF,
        timezone="Asia/Ho_Chi_Minh",
        known_day=date(2026, 11, 30),
        allow_context_date=True,
    )
    runtime = SimpleNamespace(context=ctx)
    raw = await parse_time.coroutine(
        date_kind="none",
        hour=3,
        part_of_day="none",
        runtime=runtime,
    )
    payload = json.loads(raw)
    assert payload["status"] == "valid"
    assert payload["date"] == "2026-11-30"
    assert payload["time"] == "15:00"
    assert payload["iso"] == "2026-11-30T15:00:00+07:00"


def test_parse_time_schema_hides_runtime():
    assert "runtime" not in parse_time.args


def test_evaluate_parse_time_preserves_reference_timezone():
    tokyo = ZoneInfo("Asia/Tokyo")
    tokyo_ref = datetime(2026, 11, 29, 13, 20, tzinfo=tokyo)

    out = _eval({"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 15}, ref=tokyo_ref)
    assert out.status == "valid"
    assert out.iso == "2026-11-30T15:00:00+09:00"

    snapped = _eval({"date_kind": "relative_day", "relative_day": "today", "hour": 13, "minute": 15}, ref=tokyo_ref)
    assert snapped.status == "valid"
    assert snapped.iso == "2026-11-29T13:30:00+09:00"

    now_book = _eval({"is_now": True, "purpose": "booking_slot"}, ref=tokyo_ref)
    assert now_book.status == "valid"
    assert now_book.iso == "2026-11-29T13:30:00+09:00"

    naive_ref = datetime(2026, 11, 29, 13, 20)
    naive_out = _eval({"date_kind": "relative_day", "relative_day": "tomorrow", "hour": 15}, ref=naive_ref)
    assert naive_out.status == "valid"
    assert naive_out.iso == "2026-11-30T15:00:00+07:00"
