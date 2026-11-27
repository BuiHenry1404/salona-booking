"""Read current salon facts before creating a booking proposal."""

from datetime import datetime

from motor.motor_asyncio import AsyncIOMotorDatabase

from app.core.clock import ensure_aware, now_utc, to_local
from app.core.config import settings
from app.core.slots import SLOT_MINUTES
from app.core.vi_format import format_vi_datetime
from app.models.user import User
from app.services.appointment import AppointmentService


def _instant(moment: dict | None) -> datetime | None:
    if not isinstance(moment, dict):
        return None
    try:
        value = datetime.fromisoformat(moment["iso"])
    except (KeyError, TypeError, ValueError):
        return None
    return to_local(value) if value.utcoffset() is not None else None


class ProposalValidator:
    def __init__(self, db: AsyncIOMotorDatabase):
        self.appointments = AppointmentService(db)

    async def validate(self, user: User, intent: dict, *, asked_at: datetime) -> dict:
        kind = intent["kind"]
        if kind not in {"book", "move", "cancel"}:
            raise ValueError("Unknown booking kind")
        cutoff = max(ensure_aware(asked_at), now_utc())
        invalid_fields = []
        target = None
        if kind in {"move", "cancel"}:
            target = await self.appointments.repo.get_by_id(intent.get("target_id"))
            if (target is None or target.user_id != str(user.id) or target.status != "booked"
                    or target.start_at <= cutoff or target.start_at != _instant(intent.get("previous_at"))):
                target = None
                invalid_fields.append("target_id")

        selected = intent["service_ids"] if kind != "cancel" else []
        keep_services = kind == "move" and not selected
        ids = target.service_ids if keep_services and target else selected
        catalog = await self.appointments.catalog.repo.find_by_ids(ids) if ids else {}
        invalid_ids = [sid for sid in ids if sid not in catalog or not catalog[sid].active]
        if invalid_ids or (kind == "book" and intent["service_wanted"] and not selected):
            invalid_fields.append("service_ids")

        nearest = []
        at = None
        if kind != "cancel":
            at = _instant(intent.get("held"))
            free = []
            if at:
                hours = await self.appointments.shop.read_current_hours()
                free = await self.appointments.find_free_slots(
                    at.date(), limit=24 * 60 // SLOT_MINUTES,
                    ignore_appointment_id=str(target.id) if target else None,
                    hours=hours, after=cutoff,
                )
            if at is None or at not in free or (intent.get("day") or {}).get("iso") != at.date().isoformat():
                invalid_fields.append("held")
                if at:
                    for slot in sorted(free, key=lambda start: (abs(start - at), start))[:3]:
                        nearest.append({"iso": to_local(slot).isoformat(), "spoken": format_vi_datetime(slot)})

        if invalid_fields:
            invalid = {"status": "invalid", "invalid_fields": invalid_fields,
                       "invalid_service_ids": invalid_ids, "nearest": nearest}
            if "service_ids" in invalid_fields:
                invalid["retained_service_ids"] = [sid for sid in ids if sid not in invalid_ids]
            return invalid

        previous_at = to_local(target.start_at).isoformat() if target else None
        if keep_services or kind == "cancel":
            duration = target.duration_minutes
        else:
            duration = sum(catalog[sid].duration_minutes for sid in selected) or settings.booking_slot_minutes
        return {
            "status": "valid", "kind": kind, "target_id": str(target.id) if target else None,
            "previous_at": previous_at, "start_at": at.isoformat() if at else previous_at,
            "service_ids": None if keep_services else list(selected), "duration_minutes": duration,
        }
