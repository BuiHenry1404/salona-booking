"""Read appointment availability and resolve upcoming bookings."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from langchain.tools import tool
from langchain_core.tools import BaseTool

from app.agents.salon.shared.text_scan import (
    scan_day_offsets,
    scan_times,
    scan_weekdays,
    split_sentences,
    words,
)
from app.agents.salon.shared.timeparse import _to_24h
from app.agents.salon.subagents.dispatch import RunContext
from app.agents.salon.subagents.time_tool import parse_time, resolve_day
from app.core.clock import TZ, now_utc, to_local
from app.core.config import settings
from app.core.text import strip_diacritics
from app.core.vi_format import format_vi_datetime
from app.models.appointment import Appointment
from app.models.shop import ShopHours
from app.services.appointment import AppointmentService
from app.services.shop import ShopService, fits_before_closing

# Đủ phủ trọn một ngày ở bước 15 phút (96 mốc), có dư — mặc định 12 mốc của
# `find_free_slots` chỉ tới gần trưa.
WHOLE_DAY = 200
# Khách lớn tuổi không nhớ nổi một danh sách: tối đa 3 mốc mỗi lần.
MAX_SLOTS_OFFERED = 3

def _moment(dt: datetime) -> dict:
    """Mốc giờ VN, cả `iso` (chép sang tool khác) lẫn `spoken` (đọc cho khách)."""
    local = to_local(dt)
    return {"iso": local.isoformat(), "spoken": format_vi_datetime(local)}


def _parse_local(value: str) -> datetime:
    """ISO luôn có múi giờ; thiếu offset thì hiểu là giờ VN."""
    parsed = datetime.fromisoformat(value.strip())
    return parsed.replace(tzinfo=TZ) if parsed.tzinfo is None else parsed


def _around(value: str, day: date) -> datetime | None:
    """"15:00" (trong `day`) hoặc ISO đầy đủ; đọc không được → None."""
    try:
        if "T" in value:
            return _parse_local(value)
        hour, minute = (int(x) for x in value.strip().split(":")[:2])
        return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)
    except (ValueError, TypeError):
        return None


def _pool(slots: list[datetime]) -> list[datetime]:
    """Ưu tiên mốc chẵn giờ (dễ nghe, dễ nhớ) khi đủ 3; không đủ thì lấy hết."""
    on_hour = [s for s in slots if to_local(s).minute == 0]
    return on_hour if len(on_hour) >= MAX_SLOTS_OFFERED else slots


def nearest_slots(slots: list[datetime], target: datetime) -> list[datetime]:
    """3 mốc gần `target` nhất, xếp theo giờ."""
    return sorted(sorted(_pool(slots), key=lambda s: abs(s - target))[:MAX_SLOTS_OFFERED])


def spread_slots(slots: list[datetime]) -> list[datetime]:
    """3 mốc rải đều (đầu, giữa, cuối) khi không có giờ nào để bám."""
    pool = _pool(slots)
    if len(pool) <= MAX_SLOTS_OFFERED:
        return list(pool)
    last = len(pool) - 1
    picks = sorted({round(i * last / (MAX_SLOTS_OFFERED - 1)) for i in range(MAX_SLOTS_OFFERED)})
    return [pool[i] for i in picks]


def _closed_on(hours: ShopHours, dt: datetime) -> bool:
    # `closed_days`: 0 = Chủ Nhật; `weekday()`: 0 = Thứ Hai.
    return (to_local(dt).weekday() + 1) % 7 in hours.closed_days


def _dumps(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _matching_appointments(upcoming: list[Appointment], phrase: str, today: date) -> list[Appointment]:
    clocks = scan_times(phrase)
    days = _requested_days(phrase, today)
    weekdays = scan_weekdays(phrase)
    if days is None:
        return []

    def matches(appt: Appointment) -> bool:
        at = to_local(appt.start_at)
        for hour, period, minute in clocks:
            resolved = _to_24h(hour, strip_diacritics(period) if period else None)
            if resolved is None and not period:
                if at.hour % 12 != hour % 12:
                    return False
            elif at.hour != resolved:
                return False
            if at.minute != (minute or 0):
                return False
        return (all(at.date() == day for day in days)
                and all(at.weekday() == weekday for weekday in weekdays))

    return [appt for appt in upcoming if matches(appt)]


def _requested_days(phrase: str, today: date) -> set[date] | None:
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


_MOVE_SEPARATORS = {"sang", "thành", "tới"}
_SLOT_SEPARATORS = {"và", "va", "rồi", "với", ",", ";"}


def _slot_tokens(phrase: str) -> list[str]:
    return phrase.replace(";", " ; ").replace(",", " , ").split()


def _split_at(phrase: str, separators: set[str]) -> list[str]:
    """Split at whole words while retaining numeric clock and date separators."""
    parts = [[]]
    for word in _slot_tokens(phrase):
        token = word.strip(".,;:!?").casefold()
        # “của con” / “cho con” name a person, including in unaccented text.
        pronoun = token == "con" and parts[-1] and strip_diacritics(parts[-1][-1]) in {"cua", "cho"}
        if (word in separators or token in separators) and not pronoun:
            parts.append([])
        else:
            parts[-1].append(word)
    return [" ".join(part) for part in parts]


def _day_prefix(tokens: list[str], today: date) -> list[str]:
    if not tokens:
        return []
    first = strip_diacritics(tokens[0])
    length = 2 if first in {"ngay", "hom", "thu", "chu"} else 1
    if not _requested_days(" ".join(tokens[:length]), today):
        return []
    if strip_diacritics(" ".join(tokens[length:length + 2])) in {"tuan nay", "tuan sau"}:
        length += 2
    return tokens[:length]


def _starts_with_slot_clock(phrase: str, today: date) -> bool:
    """Match an attached [day] [lúc] clock at the start of one sentence."""
    sentences = split_sentences(phrase)
    if not sentences:
        return False
    tokens = sentences[0].casefold().split()
    tokens = tokens[len(_day_prefix(tokens, today)):]
    if tokens and strip_diacritics(tokens[0]) == "luc":
        tokens = tokens[1:]
    # A clock must begin at this token, even when its unit is a separate word.
    return scan_times(" ".join(tokens[:2])) != scan_times(" ".join(tokens[1:2]))


def _move_sides(phrase: str, today: date) -> tuple[str, str]:
    """Keep an ambiguous morning marker unless a destination is attached."""
    tokens = _slot_tokens(phrase)
    for index, token in enumerate(tokens):
        marker = token.casefold()
        if marker not in _MOVE_SEPARATORS:
            continue
        source = " ".join(tokens[:index])
        destination = " ".join(tokens[index + 1:])
        if marker == "sang" and not _starts_with_slot_clock(destination, today):
            # Do not cross intervening prose to reach another clock, or remove
            # the period of a standalone morning clock.
            if scan_times(destination) or scan_times(source) != scan_times(source + " sang"):
                continue
        return source, destination
    return phrase, phrase


def _at_clause_edge(outside: str, *, before: bool) -> bool:
    stripped = outside.strip()
    edge = -1 if before else 0
    if not stripped or stripped[edge] in ",;.!?…":
        return True
    if not outside[edge].isspace():
        return False
    # A conjunction between clocks can mark a clause edge. A service
    # conjunction or the pronoun “con” inside a clause cannot cut it short.
    sentence = split_sentences(stripped)[edge]
    clause = _split_at(sentence, {",", ";"})[edge]
    tokens = clause.split()
    return (bool(tokens) and tokens[edge] in _SLOT_SEPARATORS | {"còn", "con"}
            and (len(tokens) == 1 or bool(scan_times(clause))))


def _selected_parts(quote: str | None, destination: str, today: date) -> list[str]:
    if quote is not None:
        # Examine the two edges of the actual quote. Words inside it can be
        # service conjunctions or pronouns, even when spelled like separators.
        if not quote or destination.count(quote) != 1 or len(scan_times(quote)) != 1:
            return []
        before, _, after = destination.partition(quote)
        if _at_clause_edge(before, before=True) and _at_clause_edge(after, before=False):
            return [quote]
        return []

    if len(scan_times(destination)) <= 1:
        return [destination]
    # An unscoped assignment may cover an explicit list of clock values.
    # Additional prose or questions with independent clocks need a quote.
    parts = [p for p in _split_at(destination, _SLOT_SEPARATORS) if p]
    if len(parts) < 2 or len(split_sentences(destination)) > 1 or "?" in destination:
        return []
    # Sentence-final politeness particles can follow the final clock in a list.
    tail = parts[-1].rstrip(" .!")
    head, _, last = tail.rpartition(" ")
    if strip_diacritics(last) in {"nhe", "nha", "a"}:
        parts[-1] = head
    if not all(len(scan_times(p)) == 1 and scan_times(p) != scan_times(p.rpartition(" ")[0])
               for p in parts):
        return []
    return parts if all(_starts_with_slot_clock(p, today) for p in parts[1:]) else []


def _quoted_move_context(source: str, destination: str, quote: str, today: date) -> tuple[str, str]:
    """The immediate destination may inherit a day from the same move's source."""
    if destination.count(quote) != 1:
        return quote, ""
    before = destination.partition(quote)[0]
    # A quoted clock may have an explicit day immediately attached to it.
    # Include that day in the selection so it takes precedence over the source.
    tokens = before.split()
    qualifiers = tokens[len(_day_prefix(tokens, today)):]
    if qualifiers and [strip_diacritics(word) for word in qualifiers] != ["luc"]:
        return quote, ""  # the quoted clause is separate from the move destination
    # A previously identified target may contribute no source clock at all.
    # Only the clause immediately preceding the move can supply its date.
    source_clause = _split_at(source, _SLOT_SEPARATORS | {"còn", "con"})[-1]
    return before + quote, source_clause


def _requested_slot(at: datetime, ctx: RunContext) -> bool:
    # Operation intent comes from the parent's explicit HOLD instruction.
    # Ground the selected clock in the destination, preserving a shared date.
    phrase = ctx.question.casefold()
    # Compare the original spelling: "đúng" and "dùng" are affirmative words.
    if {"hay", "hoặc", "hoac", "đừng", "dung"}.intersection(words(phrase)):
        return False
    today = ctx.today or to_local(now_utc()).date()
    quoted = ctx.request.replace("“", '"').replace("”", '"').split('"')
    if len(quoted) not in {1, 3}:
        return False
    quote = quoted[1].casefold().strip() if len(quoted) == 3 else None
    if quote is not None:
        # A sentence-initial date can set the topic for both clocks. A date
        # inside a separate inquiry belongs only to that inquiry.
        sentences = [s for s in split_sentences(phrase) if quote and quote in s]
        if len(sentences) != 1:
            return False
        sentence = sentences[0]
        prefix = _day_prefix(_slot_tokens(sentence), today)
        fallback_days = _requested_days(" ".join(prefix), today)
        source, destination = _move_sides(sentence, today)
        if destination != sentence:
            quote, source_clause = _quoted_move_context(source, destination, quote, today)
            source_days = _requested_days(source_clause, today)
            if source_days is None:
                return False
            fallback_days = source_days or fallback_days
    else:
        _, destination = _move_sides(phrase, today)
        fallback_days = _requested_days(destination, today)
        if fallback_days == set() and destination != phrase:
            fallback_days = _requested_days(phrase, today)
    if fallback_days is None:
        return False
    for part in _selected_parts(quote, destination, today):
        days = _requested_days(part, today)
        if days is None:
            continue
        days = days or fallback_days
        if not days and ctx.known_day:
            days = {ctx.known_day}
        if days != {at.date()} or any(at.weekday() != w for w in scan_weekdays(part)):
            continue
        clocks = scan_times(part)
        if len(clocks) != 1:
            continue
        # A trailing polite question leaves the preceding selection intact.
        tokens = strip_diacritics(" ".join(words(part))).removesuffix(" duoc khong").split()
        if "khong" in tokens:
            continue
        hour, period, minute = clocks[0]
        resolved = _to_24h(hour, strip_diacritics(period) if period else None)
        clock_text = f"{hour}:{minute or 0:02d}"
        if resolved is None and clock_text in (word.strip(".,;!?").lstrip("0") for word in part.split()):
            resolved = hour
        if (at.hour, at.minute) == (resolved, minute or 0):
            return True
    return False


def make_appointment_tools(ctx: RunContext) -> list[BaseTool]:
    user = ctx.user
    appointments = AppointmentService(ctx.db)
    shop = ShopService(ctx.db)

    async def _status_of(target: datetime, free: list[datetime], duration: int,
                         old: Appointment | None) -> tuple[str, Appointment | None]:
        """Vì sao giờ khách hỏi (không) trống — chỉ `taken` mới là "người khác
        đặt rồi"; `yours` là lịch của CHÍNH khách (không phải lịch đang dời)."""
        if target in free:
            return "free", None
        if target <= now_utc():
            return "time_passed", None
        hours = await shop.get_hours()
        if _closed_on(hours, target):
            return "closed_day", None
        if not fits_before_closing(hours, target, duration):
            return "outside_hours", None
        mine = await appointments.own_covering(
            user, target, ignore_appointment_id=str(old.id) if old is not None else None)
        if mine is not None:
            return "yours", mine
        return "taken", None

    async def find_free_slots(day: str, around: str | None = None,
                              replaces_appointment_id: str | None = None) -> str:
        """Read availability on a day, optionally near a time or for a move."""
        try:
            parsed_day = date.fromisoformat(day.strip())
        except ValueError:
            return _dumps({"error": "bad_day_format"})
        old = None
        if replaces_appointment_id:
            old = next((appt for appt in await appointments.upcoming_for(user)
                        if str(appt.id) == replaces_appointment_id), None)
            if old is None:
                return _dumps({"error": "appointment_not_found"})
        duration = settings.booking_slot_minutes
        # Đang dời: các mốc của chính lịch cũ tính là trống.
        free = await appointments.find_free_slots(
            parsed_day, limit=WHOLE_DAY, duration_minutes=duration,
            ignore_appointment_id=str(old.id) if old is not None else None,
        )
        payload: dict = {"day": parsed_day.isoformat()}
        target = _around(around, parsed_day) if around else None
        if target is not None:
            payload["asked"] = _moment(target)
            status, mine = await _status_of(target, free, duration, old)
            payload["asked_status"] = status
            if mine is not None:
                payload["yours"] = {"id": str(mine.id), "at": _moment(mine.start_at)}
        chosen = nearest_slots(free, target) if target else spread_slots(free)
        payload["slots"] = [_moment(slot) for slot in chosen]
        payload["more"] = len(free) > len(chosen)
        return _dumps(payload)

    @tool
    async def list_my_appointments() -> str:
        """List the current customer's future booked appointments."""
        upcoming = await appointments.upcoming_for(user)
        return _dumps({"appointments": [
            {"id": str(appt.id), "at": _moment(appt.start_at), "note": appt.note}
            for appt in upcoming
        ]})

    @tool
    async def resolve_target(selected_iso: str | None = None,
                             selection_quote: str | None = None) -> str:
        """Resolve a cancellation or move. For a specific target quote the customer's time words."""
        instruction = set(words(ctx.request))
        if instruction.isdisjoint({"cancel", "cancellation", "move", "reschedule"}):
            return _dumps({"error": "target_not_requested"})
        upcoming = await appointments.upcoming_for(user)
        if selection_quote and selection_quote.casefold() not in ctx.question.casefold():
            return _dumps({"error": "unknown_selection"})
        phrase = ctx.question
        today = ctx.today or to_local(now_utc()).date()
        if instruction.isdisjoint({"cancel", "cancellation"}):
            # A move can name both the original booking and its destination.
            # Only the source portion identifies which appointment should move.
            phrase, _ = _move_sides(phrase, today)
        upcoming = _matching_appointments(upcoming, phrase, today)
        if selected_iso:
            try:
                selected = datetime.fromisoformat(selected_iso)
            except ValueError:
                return _dumps({"error": "invalid_selection"})
            # The supplied ISO confirms a unique matching row. It cannot narrow
            # several DB candidates to a time implicitly chosen by the model.
            if len(upcoming) == 1 and upcoming[0].start_at != selected:
                upcoming = []
        candidates = [{"appointment_id": str(a.id), "previous_at": _moment(a.start_at),
                       "status": a.status, "service_ids": list(a.service_ids)} for a in upcoming]
        return _dumps({"candidates": candidates,
                       "target": candidates[0] if len(candidates) == 1 else None})

    @tool
    async def hold_slot(iso: str, replaces_appointment_id: str | None = None) -> str:
        """Validate the exact requested moment for booking or moving."""
        instruction = words(ctx.request)
        if instruction[:1] != ["hold"] or "or" in instruction:
            return _dumps({"error": "explicit_hold_required"})
        try:
            at = datetime.fromisoformat(iso)
        except ValueError:
            return _dumps({"error": "invalid_time"})
        if at.tzinfo is None or at <= now_utc():
            return _dumps({"error": "invalid_time"})
        local = to_local(at)
        if not _requested_slot(local, ctx):
            return _dumps({"error": "time_not_selected"})
        checked = json.loads(await find_free_slots(
            local.date().isoformat(), local.isoformat(), replaces_appointment_id))
        if checked.get("asked_status") != "free":
            return _dumps({"error": checked.get("error", "slot_unavailable"), "availability": checked})
        return _dumps({"held": {**_moment(local), "replaces_appointment_id": replaces_appointment_id}})

    return [parse_time, tool(find_free_slots), list_my_appointments, resolve_target, hold_slot]
