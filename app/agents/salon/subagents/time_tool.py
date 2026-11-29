"""Pure-Python structured temporal parser shared by appointment and shop_info subagents."""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from langchain.tools import ToolRuntime
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from app.agents.salon.shared.timeparse import _to_24h
from app.core.clock import TZ, ensure_aware, now_utc
from app.core.config import settings
from app.core.slots import SLOT_MINUTES, next_slot_after
from app.core.vi_format import format_vi_datetime
from app.models.shop import ShopHours
from app.services.shop import ShopService

MAX_DAYS_AHEAD = 90

DateKind = Literal[
    "none",
    "relative_day",
    "weekday",
    "relative_weekday",
    "exact_date",
    "ambiguous",
]
RelativeDay = Literal["today", "tomorrow", "day_after_tomorrow"]
PartOfDay = Literal["sang", "trua", "chieu", "toi", "none"]
TimePurpose = Literal["booking_slot", "inquiry", "target_booking"]
ParseTimeStatus = Literal["valid", "incomplete", "ambiguous", "needs_confirmation", "invalid"]

_RELATIVE_DAY_OFFSETS: dict[str, int] = {
    "today": 0,
    "tomorrow": 1,
    "day_after_tomorrow": 2,
}


class TemporalExtraction(BaseModel):
    date_kind: DateKind = "none"
    relative_day: RelativeDay | None = None
    weekday: int | None = None
    week_offset: int | None = None
    day_of_month: int | None = None
    month: int | None = None
    year: int | None = None
    hour: int | None = None
    minute: int | None = None
    part_of_day: PartOfDay = "none"
    is_now: bool = False
    approximate: bool = False
    purpose: TimePurpose = "booking_slot"


class ParseTimeOutput(BaseModel):
    status: ParseTimeStatus
    purpose: TimePurpose = "booking_slot"
    date: str | None = None
    time: str | None = None
    iso: str | None = None
    spoken: str | None = None
    missing_fields: list[str] = Field(default_factory=list)
    reason: str | None = None


def _hhmm_minutes(hhmm: str) -> int:
    h, m = (int(piece) for piece in hhmm.split(":")[:2])
    return h * 60 + m


def _fits_open_window(hours: ShopHours, hour: int, minute: int, slot_minutes: int) -> bool:
    """Check open_time..close_time independently of closed_days."""
    start = hour * 60 + minute
    return _hhmm_minutes(hours.open_time) <= start and start + slot_minutes <= _hhmm_minutes(hours.close_time)


def _date_fields_consistent(ext: TemporalExtraction) -> bool:
    kind = ext.date_kind
    has_rel = ext.relative_day is not None
    has_wd = ext.weekday is not None
    has_wo = ext.week_offset is not None
    has_exact = any(v is not None for v in (ext.day_of_month, ext.month, ext.year))
    if kind in {"none", "ambiguous"}:
        return not (has_rel or has_wd or has_wo or has_exact)
    if kind == "relative_day":
        return has_rel and not (has_wd or has_wo or has_exact)
    if kind == "weekday":
        return has_wd and not (has_rel or has_wo or has_exact)
    if kind == "relative_weekday":
        return has_wd and not (has_rel or has_exact)
    if kind == "exact_date":
        return ext.day_of_month is not None and ext.month is not None and not (has_rel or has_wd or has_wo)
    return False


def resolve_date(
    extraction: TemporalExtraction,
    reference_datetime: datetime,
    *,
    context_date: date | None = None,
    allow_context_date: bool = False,
) -> tuple[date | None, str | None]:
    if not _date_fields_consistent(extraction):
        return None, "conflicting_date_fields"

    today = reference_datetime.date()
    kind = extraction.date_kind

    if kind == "ambiguous":
        return None, "ambiguous_date"

    if kind == "relative_day":
        offset = _RELATIVE_DAY_OFFSETS[extraction.relative_day]  # type: ignore[index]
        return today + timedelta(days=offset), None

    if kind == "weekday":
        wd = extraction.weekday
        if wd is None or not 0 <= wd <= 6:
            return None, "invalid_date"
        days_ahead = (wd - today.weekday()) % 7
        return today + timedelta(days=days_ahead), None

    if kind == "relative_weekday":
        wd = extraction.weekday
        if wd is None or not 0 <= wd <= 6:
            return None, "invalid_date"
        w_offset = 1 if extraction.week_offset is None else extraction.week_offset
        monday_this_week = today - timedelta(days=today.weekday())
        target = monday_this_week + timedelta(days=7 * w_offset + wd)
        if target < today:
            return target, "time_passed"
        if target > today + timedelta(days=MAX_DAYS_AHEAD):
            return target, "too_far"
        return target, None

    if kind == "exact_date":
        day_of_month = extraction.day_of_month
        month = extraction.month
        if day_of_month is None or month is None:
            return None, "invalid_date"
        if extraction.year is not None:
            try:
                target = date(extraction.year, month, day_of_month)
            except ValueError:
                return None, "invalid_date"
        else:
            try:
                target = date(today.year, month, day_of_month)
            except ValueError:
                target = None
            if target is None or (target < today and month < today.month):
                try:
                    target = date(today.year + 1, month, day_of_month)
                except ValueError:
                    return None, "invalid_date"
        if target < today:
            return target, "time_passed"
        if target > today + timedelta(days=MAX_DAYS_AHEAD):
            return target, "too_far"
        return target, None

    if kind == "none" and allow_context_date and context_date is not None:
        if context_date < today:
            return context_date, "time_passed"
        if context_date > today + timedelta(days=MAX_DAYS_AHEAD):
            return context_date, "too_far"
        return context_date, None

    return None, None


def resolve_time(
    extraction: TemporalExtraction,
    *,
    shop_hours: ShopHours | None = None,
) -> tuple[time | None, str | None]:
    hour = extraction.hour
    if hour is None:
        return None, None

    minute = 0 if extraction.minute is None else extraction.minute
    if not (0 <= hour <= 23) or not (0 <= minute <= 59):
        return None, "invalid_time"

    part = None if extraction.part_of_day == "none" else extraction.part_of_day
    resolved_hour = _to_24h(hour, part)
    if resolved_hour is not None:
        return time(hour=resolved_hour, minute=minute), None

    if part is not None:
        return None, "invalid_time"

    if shop_hours is not None and 1 <= hour <= 12:
        candidates = sorted({hour % 12, (hour % 12) + 12})
        viable = [h for h in candidates if _fits_open_window(shop_hours, h, minute, settings.booking_slot_minutes)]
        if len(viable) == 1:
            return time(hour=viable[0], minute=minute), None

    return None, "ambiguous_meridiem"


def evaluate_parse_time(
    extraction: TemporalExtraction,
    *,
    reference_datetime: datetime,
    context_date: date | None = None,
    allow_context_date: bool = False,
    shop_hours: ShopHours | None = None,
) -> ParseTimeOutput:
    local_ref = ensure_aware(reference_datetime)
    tz = local_ref.tzinfo or TZ
    p = extraction.purpose

    if extraction.is_now:
        has_other_fields = (
            extraction.date_kind != "none"
            or extraction.part_of_day != "none"
            or any(v is not None for v in (
                extraction.relative_day, extraction.weekday, extraction.week_offset,
                extraction.day_of_month, extraction.month, extraction.year,
                extraction.hour, extraction.minute,
            ))
        )
        if has_other_fields:
            return ParseTimeOutput(status="invalid", purpose=p, missing_fields=[], reason="conflicting_date_fields")
        if p == "target_booking":
            return ParseTimeOutput(status="invalid", purpose=p, missing_fields=[], reason="invalid_time")
        start = local_ref.replace(second=0, microsecond=0) if p == "inquiry" else next_slot_after(local_ref).astimezone(tz)
        if extraction.approximate:
            return ParseTimeOutput(
                status="needs_confirmation",
                purpose=p,
                date=start.date().isoformat(),
                time=start.strftime("%H:%M"),
                iso=None,
                spoken=format_vi_datetime(start),
                missing_fields=[],
                reason="approximate_time",
            )
        return ParseTimeOutput(
            status="valid",
            purpose=p,
            date=start.date().isoformat(),
            time=start.strftime("%H:%M"),
            iso=start.isoformat(),
            spoken=format_vi_datetime(start),
            missing_fields=[],
            reason=None,
        )

    resolved_day, day_issue = resolve_date(
        extraction,
        local_ref,
        context_date=context_date,
        allow_context_date=allow_context_date,
    )
    resolved_clock, time_issue = resolve_time(extraction, shop_hours=shop_hours)

    day_str = resolved_day.isoformat() if resolved_day is not None else None
    time_str = resolved_clock.strftime("%H:%M") if resolved_clock is not None else None

    if day_issue in {"conflicting_date_fields", "invalid_date", "time_passed", "too_far"}:
        return ParseTimeOutput(status="invalid", purpose=p, date=day_str, time=time_str, missing_fields=[], reason=day_issue)

    if time_issue == "invalid_time":
        return ParseTimeOutput(status="invalid", purpose=p, date=day_str, time=None, missing_fields=[], reason="invalid_time")

    if day_issue == "ambiguous_date":
        missing = ["day"]
        if time_issue == "ambiguous_meridiem":
            missing.append("part_of_day")
        return ParseTimeOutput(status="ambiguous", purpose=p, date=None, time=time_str, missing_fields=missing, reason="ambiguous_date")

    if resolved_day is None:
        if time_issue == "ambiguous_meridiem":
            return ParseTimeOutput(status="incomplete", purpose=p, missing_fields=["day", "part_of_day"], reason="missing_date_and_meridiem")
        if resolved_clock is None:
            return ParseTimeOutput(status="incomplete", purpose=p, missing_fields=["day", "time"], reason="missing_date_and_time")
        return ParseTimeOutput(status="incomplete", purpose=p, time=time_str, missing_fields=["day"], reason="missing_date")

    if time_issue == "ambiguous_meridiem":
        return ParseTimeOutput(status="ambiguous", purpose=p, date=day_str, missing_fields=["part_of_day"], reason="ambiguous_meridiem")

    if resolved_clock is None:
        return ParseTimeOutput(status="incomplete", purpose=p, date=day_str, missing_fields=["time"], reason="missing_time")

    start_at = datetime.combine(resolved_day, resolved_clock, tzinfo=tz)
    past = start_at < local_ref.replace(second=0, microsecond=0) if p == "inquiry" else start_at <= local_ref
    if extraction.date_kind == "weekday" and resolved_day == local_ref.date() and past:
        return ParseTimeOutput(
            status="ambiguous",
            purpose=p,
            date=None,
            time=time_str,
            iso=None,
            missing_fields=["week"],
            reason="ambiguous_week",
        )
    if start_at > local_ref + timedelta(days=MAX_DAYS_AHEAD):
        return ParseTimeOutput(status="invalid", purpose=p, date=day_str, time=time_str, missing_fields=[], reason="too_far")
    if p == "booking_slot":
        if start_at <= local_ref - timedelta(minutes=SLOT_MINUTES):
            return ParseTimeOutput(status="invalid", purpose=p, date=day_str, time=time_str, missing_fields=[], reason="time_passed")
        if start_at.minute % SLOT_MINUTES != 0:
            return ParseTimeOutput(
                status="invalid",
                purpose=p,
                date=day_str,
                time=time_str,
                iso=None,
                missing_fields=[],
                reason="off_grid",
            )
        if local_ref - timedelta(minutes=SLOT_MINUTES) < start_at <= local_ref:
            start_at = next_slot_after(local_ref).astimezone(tz)
    elif past:
        return ParseTimeOutput(status="invalid", purpose=p, date=day_str, time=time_str, missing_fields=[], reason="time_passed")

    if extraction.approximate:
        return ParseTimeOutput(
            status="needs_confirmation",
            purpose=p,
            date=start_at.date().isoformat(),
            time=start_at.strftime("%H:%M"),
            iso=None,
            spoken=format_vi_datetime(start_at),
            missing_fields=[],
            reason="approximate_time",
        )

    return ParseTimeOutput(
        status="valid",
        purpose=p,
        date=start_at.date().isoformat(),
        time=start_at.strftime("%H:%M"),
        iso=start_at.isoformat(),
        spoken=format_vi_datetime(start_at),
        missing_fields=[],
        reason=None,
    )


@tool
async def parse_time(
    date_kind: Annotated[DateKind, Field(
        description="Date expression type from customer words ONLY: none (no date stated), "
                    "relative_day, weekday, relative_weekday, exact_date, or ambiguous.",
    )] = "none",
    relative_day: Annotated[RelativeDay | None, Field(
        description="ONLY for date_kind=relative_day: today, tomorrow, or day_after_tomorrow.",
    )] = None,
    weekday: Annotated[int | None, Field(
        description="ONLY for weekday or relative_weekday: 0=Monday..6=Sunday.",
    )] = None,
    week_offset: Annotated[int | None, Field(
        description="ONLY for relative_weekday: 0=this week, 1=next week (default 1).",
    )] = None,
    day_of_month: Annotated[int | None, Field(
        description="ONLY for exact_date: calendar day 1..31.",
    )] = None,
    month: Annotated[int | None, Field(
        description="ONLY for exact_date: calendar month 1..12.",
    )] = None,
    year: Annotated[int | None, Field(
        description="ONLY for exact_date: optional 4-digit year.",
    )] = None,
    hour: Annotated[int | None, Field(
        description="Clock hour as said by customer (1-12 with part_of_day, or 0-23).",
    )] = None,
    minute: Annotated[int | None, Field(
        description="Minute 0-59, or null when on the hour.",
    )] = None,
    part_of_day: Annotated[PartOfDay, Field(
        description="Period stated by customer: sang (morning), trua (noon), chieu (afternoon), "
                    "toi (evening); or none if not stated.",
    )] = "none",
    is_now: Annotated[bool, Field(
        description="True only when the customer asks for right now / immediately.",
    )] = False,
    approximate: Annotated[bool, Field(
        description="True when the customer uses approximate wording like around or about.",
    )] = False,
    purpose: Annotated[TimePurpose, Field(
        description="Why this time is being parsed: booking_slot (new/destination slot to book or move to), "
                    "inquiry (availability or hours question only), or target_booking (existing booking to move or cancel).",
    )] = "booking_slot",
    runtime: ToolRuntime[Any] = None,
) -> str:
    """Resolve structured date and time components from customer words into ParseTimeOutput JSON.
    Never compute dates or ISO strings yourself. Returns status (valid, incomplete, ambiguous,
    needs_confirmation, invalid), date, time, iso (only when valid), spoken, missing_fields, reason."""
    ctx = runtime.context if runtime is not None else None
    tz = ZoneInfo(getattr(ctx, "timezone", "Asia/Ho_Chi_Minh") or "Asia/Ho_Chi_Minh")
    ref = getattr(ctx, "reference_datetime", None)
    if ref is None:
        ref = now_utc().astimezone(tz)
    else:
        ref = ref.astimezone(tz) if ref.tzinfo is not None else ref.replace(tzinfo=tz)

    shop_hours: ShopHours | None = None
    db = getattr(ctx, "db", None)
    if db is not None and hour is not None and 1 <= hour <= 12 and part_of_day == "none":
        shop_hours = await ShopService(db).read_current_hours()

    effective_purpose: TimePurpose = "inquiry" if getattr(ctx, "domain", None) == "shop_info" else purpose
    extraction = TemporalExtraction(
        date_kind=date_kind,
        relative_day=relative_day,
        weekday=weekday,
        week_offset=week_offset,
        day_of_month=day_of_month,
        month=month,
        year=year,
        hour=hour,
        minute=minute,
        part_of_day=part_of_day,
        is_now=is_now,
        approximate=approximate,
        purpose=effective_purpose,
    )
    output = evaluate_parse_time(
        extraction,
        reference_datetime=ref,
        context_date=getattr(ctx, "known_day", None),
        allow_context_date=bool(getattr(ctx, "allow_context_date", False)),
        shop_hours=shop_hours,
    )
    return json.dumps(output.model_dump(mode="json"), ensure_ascii=False)
