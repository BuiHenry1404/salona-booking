"""Read appointment availability and resolve upcoming bookings."""
from __future__ import annotations

import json
from datetime import date, datetime
from typing import Annotated, Optional

from langchain.tools import tool
from langchain_core.tools import BaseTool
from pydantic import Field

from app.agents.salon.subagents.dispatch import RunContext
from app.agents.salon.subagents.time_tool import parse_time
from app.core.clock import TZ, ensure_aware, now_utc, to_local
from app.core.config import settings
from app.core.slots import SLOT_MINUTES
from app.core.vi_format import format_vi_datetime
from app.models.appointment import Appointment
from app.models.shop import ShopHours
from app.services.appointment import AppointmentService
from app.services.shop import ShopService, fits_before_closing

WHOLE_DAY = 200
MAX_SLOTS_OFFERED = 3


def _moment(dt: datetime) -> dict:
    local = to_local(dt)
    return {"iso": local.isoformat(), "spoken": format_vi_datetime(local)}


def _parse_local(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.strip())
    return parsed.replace(tzinfo=TZ) if parsed.tzinfo is None else parsed


def _around(value: str, day: date) -> datetime | None:
    try:
        if "T" in value:
            return _parse_local(value)
        hour, minute = (int(x) for x in value.strip().split(":")[:2])
        return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)
    except (ValueError, TypeError):
        return None


def _pool(slots: list[datetime]) -> list[datetime]:
    on_hour = [s for s in slots if to_local(s).minute == 0]
    return on_hour if len(on_hour) >= MAX_SLOTS_OFFERED else slots


def nearest_slots(slots: list[datetime], target: datetime) -> list[datetime]:
    return sorted(sorted(slots, key=lambda s: abs(s - target))[:MAX_SLOTS_OFFERED])


def spread_slots(slots: list[datetime]) -> list[datetime]:
    pool = _pool(slots)
    if len(pool) <= MAX_SLOTS_OFFERED:
        return list(pool)
    last = len(pool) - 1
    picks = sorted({round(i * last / (MAX_SLOTS_OFFERED - 1)) for i in range(MAX_SLOTS_OFFERED)})
    return [pool[i] for i in picks]


def _closed_on(hours: ShopHours, dt: datetime) -> bool:
    return (to_local(dt).weekday() + 1) % 7 in hours.closed_days


def _dumps(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _candidate(appt: Appointment) -> dict:
    return {
        "appointment_id": str(appt.id),
        "previous_at": _moment(appt.start_at),
        "status": appt.status,
        "service_ids": list(appt.service_ids),
    }


def make_appointment_tools(ctx: RunContext) -> list[BaseTool]:
    user = ctx.user
    appointments = AppointmentService(ctx.db)
    shop = ShopService(ctx.db)

    def _ref_now() -> datetime:
        return ensure_aware(ctx.reference_datetime) if ctx.reference_datetime is not None else now_utc()

    async def _status_of(target: datetime, free: list[datetime], duration: int,
                         old: Appointment | None) -> tuple[str, Appointment | None]:
        if target in free:
            return "free", None
        if target <= _ref_now():
            return "time_passed", None
        hours = await shop.get_hours()
        if _closed_on(hours, target):
            return "closed_day", None
        if not fits_before_closing(hours, target, duration):
            return "outside_hours", None
        if to_local(target).minute % SLOT_MINUTES != 0:
            return "off_grid", None
        mine = await appointments.own_covering(
            user, target, ignore_appointment_id=str(old.id) if old is not None else None)
        if mine is not None:
            return "yours", mine
        return "taken", None

    async def _check_day(day: str, around: str | None = None,
                         replaces_appointment_id: str | None = None) -> dict:
        try:
            parsed_day = date.fromisoformat(day.strip())
        except ValueError:
            return {"error": "bad_day_format"}
        old = None
        if replaces_appointment_id:
            old = next((appt for appt in await appointments.upcoming_for(user)
                        if str(appt.id) == replaces_appointment_id), None)
            if old is None:
                return {"error": "appointment_not_found"}
        duration = settings.booking_slot_minutes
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
        return payload

    @tool
    async def find_free_slots(
        day: Annotated[str, Field(description="YYYY-MM-DD copied from parse_time's date.")],
        around: Annotated[Optional[str], Field(
            description="Optional HH:MM (from parse_time's time) or full ISO (from parse_time's iso).",
        )] = None,
        replaces_appointment_id: Annotated[Optional[str], Field(
            description="For moves: existing appointment_id being moved.",
        )] = None,
    ) -> str:
        """Read availability on a day, optionally near a time or for a move."""
        return _dumps(await _check_day(day, around, replaces_appointment_id))

    @tool
    async def list_my_appointments() -> str:
        """List the current customer's future booked appointments."""
        upcoming = await appointments.upcoming_for(user)
        return _dumps({"appointments": [
            {"id": str(appt.id), "at": _moment(appt.start_at), "note": appt.note}
            for appt in upcoming
        ]})

    @tool
    async def resolve_target(
        selected_iso: Annotated[Optional[str], Field(
            description="Optional full ISO datetime copied from parse_time(purpose='target_booking') THIS turn. "
                        "Whenever the customer mentions an existing appointment's time (even if already shown in <context> Upcoming), "
                        "you MUST call parse_time(..., purpose='target_booking') first—never copy an ISO straight from <context>.",
        )] = None,
        selected_service_id: Annotated[Optional[str], Field(
            description="Optional service_id copied from service_task(purpose='cancel_target' or 'move_target') THIS turn when the customer explicitly identified an existing booking by service.",
        )] = None,
    ) -> str:
        """Resolve an existing appointment for validate_move or resolve_cancel actions. Always includes all_upcoming."""
        if ctx.action not in {"validate_move", "resolve_cancel"}:
            return _dumps({"error": "target_not_requested"})
        upcoming = await appointments.upcoming_for(user)
        all_upcoming = [_candidate(a) for a in upcoming]
        matched = list(upcoming)
        applied_filters: list[str] = []
        if selected_iso is not None:
            try:
                selected = datetime.fromisoformat(selected_iso.strip())
            except ValueError:
                return _dumps({"error": "invalid_selection"})
            if selected.tzinfo is None:
                return _dumps({"error": "invalid_selection"})
            matched = [a for a in matched if ensure_aware(a.start_at) == ensure_aware(selected)]
            applied_filters.append("iso")
        if selected_service_id is not None:
            matched = [a for a in matched if selected_service_id in a.service_ids]
            applied_filters.append("service")
        candidates = [_candidate(a) for a in matched]
        selected_by: str | None = (
            "+".join(applied_filters)
            if applied_filters
            else ("unique" if len(all_upcoming) == 1 else None)
        )
        return _dumps({
            "candidates": candidates,
            "target": candidates[0] if len(candidates) == 1 else None,
            "all_upcoming": all_upcoming,
            "applied_filters": applied_filters,
            "selected_by": selected_by,
            "selected_service_id": selected_service_id,
        })

    @tool
    async def hold_slot(
        iso: Annotated[str, Field(
            description="Full ISO datetime copied unchanged from a valid parse_time result.",
        )],
        replaces_appointment_id: Annotated[Optional[str], Field(
            description="For moves: appointment_id of the booking being moved.",
        )] = None,
    ) -> str:
        """Validate exact slot availability for validate_book or validate_move actions."""
        if ctx.action not in {"validate_book", "validate_move"}:
            return _dumps({"error": "explicit_hold_required"})
        try:
            at = datetime.fromisoformat(iso.strip())
        except ValueError:
            return _dumps({"error": "invalid_time"})
        if at.tzinfo is None or at <= _ref_now():
            return _dumps({"error": "invalid_time"})
        local = to_local(at)
        checked = await _check_day(local.date().isoformat(), local.isoformat(), replaces_appointment_id)
        if checked.get("asked_status") != "free":
            return _dumps({"error": checked.get("error", "slot_unavailable"), "availability": checked})
        return _dumps({"held": {**_moment(local), "replaces_appointment_id": replaces_appointment_id}})

    return [parse_time, find_free_slots, list_my_appointments, resolve_target, hold_slot]
