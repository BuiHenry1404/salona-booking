"""Tool `parse_time` dùng chung cho agent Đặt lịch và Thông tin tiệm (spec
§3.1, §4.1): agent con điền các trường CÓ CẤU TRÚC nó đọc được từ câu khách,
CODE quy ra ngày giờ (`shared/timeparse.py::parse_vi_time`) — model không bao
giờ tự tính ngày, Orchestrator không đọc giờ.

Quy ước thứ trong tuần: 0 = Thứ Hai .. 6 = Chủ Nhật — cùng quy ước với
`text_scan.scan_weekdays` (veto/guard so lại được), KHÔNG phải quy ước
`ShopHours.closed_days` (0 = Chủ Nhật).
"""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from typing import Any, Literal, Optional

from langchain.tools import ToolRuntime
from langchain_core.tools import tool

from app.agents.salon.shared.text_scan import (
    scan_day_offsets,
    scan_numeric_clocks,
    scan_times,
    scan_weekdays,
    words,
)
from app.agents.salon.shared.timeparse import parse_vi_time
from app.core.clock import TZ, now_utc, to_local
from app.core.config import settings
from app.core.text import strip_diacritics
from app.core.vi_format import format_vi_datetime
from app.services.shop import ShopService, fits_before_closing

_ALLOWED_PERIODS = frozenset({"sang", "trua", "chieu", "toi"})


def period_from_customer(question: str, hour: int) -> Optional[str]:
    """Part of day the customer typed for `hour` in `question`, when exactly
    one distinct period is said for that hour — else `None` (missing, or
    conflicting, so `parse_vi_time` keeps asking instead of guessing)."""
    periods = {
        bare for h, period, _minute in scan_times(question)
        if h == hour and period is not None
        for bare in [strip_diacritics(period)]
        if bare in _ALLOWED_PERIODS
    }
    if len(periods) == 1:
        return next(iter(periods))
    return None


# `ParsedTime.missing` (chữ tiếng Việt, dữ liệu của timeparse) → mã tiếng Anh
# cùng tên với `QuestionField` để agent con điền `question_fields` không cần dịch.
_MISSING_CODES = {
    "giờ cụ thể": "time",
    "sáng hay chiều": "part_of_day",
    "ngày nào": "day",
    "tuần này hay tuần sau": "week",
    "ngày khác — giờ đó qua mất rồi": "time_passed",
    "ngày gần hơn": "too_far",
}


def resolve_day(
    today: date, *, day: Optional[str], weekday: Optional[int], day_offset: Optional[int],
    next_week: Optional[bool],
) -> tuple[Optional[str], bool]:
    """(ngày YYYY-MM-DD hoặc None, tuần còn mơ hồ không). Ưu tiên: `day` >
    `day_offset` > `weekday`.

    Thứ không nói tuần: thứ đó của tuần này đã qua → chắc chắn tuần sau; còn
    tới (kể cả hôm nay) → mơ hồ, để `parse_vi_time` hỏi "tuần này hay tuần
    sau" thay vì đoán (hành vi `ambiguous_week` của gói cũ)."""
    if day:
        return day, False
    if day_offset is not None:
        return (today + timedelta(days=day_offset)).isoformat(), False
    if weekday is None or not 0 <= weekday <= 6:
        return None, False
    this_week = today + timedelta(days=weekday - today.weekday())
    if next_week is True:
        return (this_week + timedelta(days=7)).isoformat(), False
    if next_week is False:
        return this_week.isoformat(), False
    if this_week < today:
        return (this_week + timedelta(days=7)).isoformat(), False
    return None, True


def requested_days(phrase: str, today: date) -> set[date] | None:
    """Dates explicitly identified in one customer phrase, in the salon timezone."""
    days = {today + timedelta(days=n) for n in scan_day_offsets(phrase)}
    bare = strip_diacritics(phrase.casefold())
    next_week = True if "tuan sau" in bare else False if "tuan nay" in bare else None
    for weekday in scan_weekdays(phrase):
        iso, _ = resolve_day(today, day=None, weekday=weekday, day_offset=None, next_week=next_week)
        if iso:
            days.add(date.fromisoformat(iso))
    # Keep date separators while discarding the surrounding text and punctuation.
    numeric = "".join(c if c in "0123456789-/" else " " for c in phrase)
    for token in numeric.split():
        if "/" in token:
            pieces = token.split("/")
            if len(pieces) not in {2, 3} or not all(piece.isdigit() for piece in pieces):
                continue
            d, m = pieces[:2]
            year = int(pieces[2]) if len(pieces) == 3 else today.year
            try:
                days.add(date(year, int(m), int(d)))
            except ValueError:
                return None
        elif len(token) == 10 and token.count("-") == 2:
            try:
                days.add(date.fromisoformat(token))
            except ValueError:
                return None
    return days


def hold_requested(request: str) -> bool:
    instruction = words(request)
    return instruction[:1] == ["hold"] and "or" not in instruction


async def bare_booking_hour(db, phrase: str, day: date, hour: int, minute: int) -> int | None:
    """An explicit 24-hour clock wins. A spoken bare hour needs one viable business window."""
    if (hour, minute) in scan_numeric_clocks(phrase):
        return hour
    if not 1 <= hour <= 12 or not 0 <= minute <= 59:
        return None
    hours = await ShopService(db).read_current_hours()
    options = [h for h in (hour % 12, hour % 12 + 12)
               if fits_before_closing(hours, datetime.combine(day, time(h, minute), TZ),
                                      settings.booking_slot_minutes)]
    return options[0] if len(options) == 1 else None


@tool
async def parse_time(
    day: Optional[str] = None,
    weekday: Optional[int] = None,
    day_offset: Optional[int] = None,
    next_week: Optional[bool] = None,
    hour: Optional[int] = None,
    minute: Optional[int] = None,
    part_of_day: Optional[Literal["sang", "trua", "chieu", "toi"]] = None,
    runtime: ToolRuntime[Any] = None,
) -> str:
    """Turn what the customer said about a time into an exact moment. Call it
    for EVERY time the customer mentions; never compute a date or an ISO
    string yourself. Fill only what the customer actually said:
    - `day`: YYYY-MM-DD copied from the 14-day calendar in the context block.
    - `day_offset`: days from today (0 = today, 1 = tomorrow, 2 = the day after).
    - `weekday`: 0 = Monday ... 6 = Sunday. `next_week`: true if they said next
      week, false if they said this week, null if they did not say.
    - `hour`: the clock hour as said (1-12 with `part_of_day`, or 0-23).
    - `minute`: 0-59 (null = on the hour). `part_of_day`: morning "sang",
      noon "trua", afternoon "chieu", evening "toi" — only if they said it.
    Result: {"iso", "spoken"} — copy `iso` unchanged into other tools and use
    `spoken` when you describe the time. Or {"missing": [...]} with codes
    "day", "week", "time", "part_of_day", "time_passed", "too_far" (and `day`
    when the date is known): that piece must be asked from the customer."""
    if part_of_day is None and hour is not None and 1 <= hour <= 12 and runtime is not None:
        question = getattr(runtime.context, "question", "") or ""
        part_of_day = period_from_customer(question, hour)
    now = now_utc()
    resolved_day, ambiguous_week = resolve_day(
        to_local(now).date(), day=day, weekday=weekday, day_offset=day_offset,
        next_week=next_week,
    )
    ctx = runtime.context if runtime is not None else None
    booking = ctx is not None and hold_requested(getattr(ctx, "request", ""))
    clocks = scan_times(ctx.question) if booking else []
    customer_clock = clocks[0] if len(clocks) == 1 else None
    session_day = None
    if (customer_clock and resolved_day is None and not ambiguous_week and ctx.known_day
            and requested_days(ctx.question, to_local(now).date()) == set() and not scan_weekdays(ctx.question)):
        session_day = ctx.known_day
    parsed = await parse_vi_time(
        now, day=resolved_day, hour=hour, minute=minute or 0, part_of_day=part_of_day,
        ambiguous_week=ambiguous_week, session_day=session_day,
    )
    if (customer_clock and parsed.partial_date and parsed.missing == ["sáng hay chiều"]
            and customer_clock[0] == hour and customer_clock[1] is None
            and (customer_clock[2] or 0) == (minute or 0) and part_of_day is None):
        chosen = await bare_booking_hour(ctx.db, ctx.question, parsed.partial_date, hour, minute or 0)
        if chosen is not None:
            parsed = parsed.with_resolved_hour(chosen, now)
    if parsed.start_at is not None:
        local = to_local(parsed.start_at)
        return json.dumps({"iso": local.isoformat(), "spoken": format_vi_datetime(local)},
                          ensure_ascii=False)
    payload: dict = {"missing": [_MISSING_CODES[piece] for piece in parsed.missing]}
    if parsed.partial_date is not None:
        payload["day"] = parsed.partial_date.isoformat()
    return json.dumps(payload, ensure_ascii=False)
