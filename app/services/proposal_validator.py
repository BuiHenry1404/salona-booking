"""Read current salon facts before creating a booking proposal."""

from collections.abc import Sequence
from datetime import datetime
from typing import Literal

from motor.motor_asyncio import AsyncIOMotorDatabase

from app.core.clock import ensure_aware, now_utc, to_local
from app.core.config import settings
from app.core.slots import SLOT_MINUTES
from app.core.vi_format import format_vi_datetime
from app.models.service import canonical_service_id
from app.models.shop import ShopHours
from app.models.user import User
from app.services.appointment import AppointmentService
from app.services.shop import fits_before_closing

HeldReason = Literal["slot_taken", "closed_day", "outside_hours", "off_grid", "past_time"]


def _instant(moment: dict | None) -> datetime | None:
    if not isinstance(moment, dict) or not isinstance(moment.get("iso"), str):
        return None
    try:
        value = datetime.fromisoformat(moment["iso"])
    except ValueError:
        return None
    return to_local(value) if value.utcoffset() is not None else None


def _closed_on(hours: ShopHours, at: datetime) -> bool:
    return (to_local(at).weekday() + 1) % 7 in hours.closed_days


def _classify_held_reason(at: datetime | None, *, cutoff: datetime, hours: ShopHours) -> HeldReason:
    if at is None:
        return "past_time"
    if ensure_aware(at) <= ensure_aware(cutoff):
        return "past_time"
    if _closed_on(hours, at):
        return "closed_day"
    if not fits_before_closing(hours, at, settings.booking_slot_minutes):
        return "outside_hours"
    if to_local(at).minute % SLOT_MINUTES != 0:
        return "off_grid"
    return "slot_taken"


class ProposalValidator:
    def __init__(self, db: AsyncIOMotorDatabase):
        self.appointments = AppointmentService(db)

    async def validate(
        self,
        user: User,
        intent: dict,
        *,
        asked_at: datetime,
        ignore_appointment_ids: Sequence[str] = (),
    ) -> dict:
        kind = intent["kind"]
        if kind not in {"book", "move", "cancel"}:
            raise ValueError(f"Unknown booking kind: {kind!r}")
        cutoff = max(ensure_aware(asked_at), now_utc())
        invalid_fields: list[str] = []
        invalid_ids: list[str] = []
        nearest: list[dict] = []
        held_reason: HeldReason | None = None

        target = None
        if kind in {"move", "cancel"}:
            target = await self.appointments.repo.get_by_id(intent.get("target_id"))
            expected_prev = _instant(intent.get("previous_at"))
            if (
                target is None
                or target.user_id != str(user.id)
                or target.status != "booked"
                or ensure_aware(target.start_at) <= cutoff
                or expected_prev is None
                or ensure_aware(target.start_at) != ensure_aware(expected_prev)
            ):
                invalid_fields.append("target_id")
                target = None

        selected = [canonical_service_id(s) for s in intent["service_ids"]] if kind != "cancel" else []
        keep_services = kind == "move" and not selected
        ids = [canonical_service_id(s) for s in target.service_ids] if keep_services and target else selected
        catalog = await self.appointments.catalog.repo.find_by_ids(ids) if ids else {}
        invalid_ids = [sid for sid in ids if sid not in catalog or not catalog[sid].active]
        if invalid_ids or (kind == "book" and intent.get("service_wanted") and not selected):
            invalid_fields.append("service_ids")

        at = _instant(intent.get("held")) if kind != "cancel" else None
        if kind != "cancel":
            hours = await self.appointments.shop.read_current_hours()
            free: list[datetime] = []
            if at is not None:
                free = await self.appointments.find_free_slots(
                    at.date(),
                    limit=24 * 60 // SLOT_MINUTES,
                    ignore_appointment_id=str(target.id) if target else None,
                    ignore_appointment_ids=ignore_appointment_ids,
                    hours=hours,
                    after=cutoff,
                )
            day_iso = (intent.get("day") or {}).get("iso")
            if at is None or at not in free or day_iso != at.date().isoformat():
                invalid_fields.append("held")
                held_reason = _classify_held_reason(at, cutoff=cutoff, hours=hours)
                if at is not None:
                    picks = sorted(free, key=lambda s: (abs(s - at), s))[:3]
                    nearest = [
                        {"iso": to_local(s).isoformat(), "spoken": format_vi_datetime(s)}
                        for s in picks
                    ]

        if invalid_fields:
            out: dict = {
                "status": "invalid",
                "invalid_fields": invalid_fields,
                "invalid_service_ids": invalid_ids,
                "held_reason": held_reason,
                "nearest": nearest,
            }
            if "service_ids" in invalid_fields:
                out["retained_service_ids"] = [sid for sid in ids if sid not in invalid_ids]
            return out

        previous_at = to_local(target.start_at).isoformat() if target else None
        duration = (
            target.duration_minutes
            if (keep_services or kind == "cancel") and target
            else (sum(catalog[sid].duration_minutes for sid in selected) or settings.booking_slot_minutes)
        )
        return {
            "status": "valid",
            "kind": kind,
            "target_id": str(target.id) if target else None,
            "previous_at": previous_at,
            "start_at": at.isoformat() if at else previous_at,
            "service_ids": None if keep_services else list(selected),
            "duration_minutes": duration,
        }
