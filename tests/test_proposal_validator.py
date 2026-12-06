from copy import deepcopy

import pytest

from app.agents.salon.booking.controller import BookingIntentController
from app.core.errors import OutsideShopHoursError
from app.core.vi_format import format_vi_datetime
from app.services.appointment import AppointmentService
from app.services.proposal_validator import ProposalValidator
from app.services.shop import ShopService
from tests.salon.booking.test_controller import (
    apply,
    artifact,
    get_service_result,
    mutation,
)
from tests.test_service_durations import future_local, make_user, seed_services


def moment(at):
    return {"iso": at.isoformat(), "spoken": format_vi_datetime(at)}


def request(kind="book", *, at=None, ids=(), target=None):
    at = at or future_local(14)
    return {
        "kind": kind, "intent_id": "intent", "held": None if kind == "cancel" else moment(at),
        "day": {"iso": at.date().isoformat(), "spoken": "ngày đã chọn"},
        "service_ids": list(ids), "service_wanted": kind == "book" and bool(ids),
        "target_id": str(target.id) if target else None,
        "previous_at": moment(target.start_at) if target else None, "asks": [],
        "status": "collecting", "blocked_by_proposal_id": None, "next_requests": [{"intent_id": "next"}],
    }


async def snapshot(db):
    return {key: await db[key].find({}).sort("_id", 1).to_list(None)
            for key in await db.list_collection_names()}


async def validate(db, user, intent, *, asked_at=None):
    original = deepcopy(intent)
    before = await snapshot(db)
    result = await ProposalValidator(db).validate(user, intent, asked_at=asked_at or future_local(8))
    assert await snapshot(db) == before
    assert intent == original
    return result


async def test_move_keeps_duration(test_db):
    await seed_services(test_db)
    user = make_user()
    original = await AppointmentService(test_db).create(
        user, future_local(14), None, service_ids=["nail-son-gel"])
    await test_db.services.update_one({"id": "nail-son-gel"}, {"$set": {"duration_minutes": 30}})
    intent = request("move", target=original, at=future_local(14, 15))
    result = await validate(test_db, user, intent)
    assert result == {
        "status": "valid", "kind": "move", "service_ids": None, "duration_minutes": 45,
        "start_at": future_local(14, 15).isoformat(), "target_id": str(original.id),
        "previous_at": future_local(14).isoformat(),
    }
    intent["service_ids"] = ["nail-son-gel", "toc-nhuom"]
    updated = await validate(test_db, user, intent)
    assert (updated["service_ids"], updated["duration_minutes"]) == (intent["service_ids"], 150)


async def test_invalid_fields_union(test_db):
    await seed_services(test_db)
    user = make_user()
    svc = AppointmentService(test_db)
    target = await svc.create(user, future_local(9), None)
    intent = request("move", ids=["toc-nhuom", "nail-son-gel", "missing"], target=target)
    assert future_local(14) in await svc.find_free_slots(future_local(14).date(), limit=100)
    await svc.create(make_user(), future_local(14), None)
    await svc.cancel(user, str(target.id))
    await test_db.services.update_one({"id": "nail-son-gel"}, {"$set": {"active": False}})
    result = await validate(test_db, user, intent)
    assert set(result["invalid_fields"]) == {"held", "target_id", "service_ids"}
    assert result["invalid_service_ids"] == ["nail-son-gel", "missing"]
    assert result["nearest"] == [moment(future_local(13)), moment(future_local(15)),
                                 moment(future_local(12, 45))]
    updated = BookingIntentController.apply_invalidations(intent, result)
    assert updated == {**intent, "target_id": None, "previous_at": None, "held": None,
                       "service_ids": ["toc-nhuom"], "asks": ["which_appointment", "time"]}
    assert intent["held"] and intent["target_id"] and len(intent["service_ids"]) == 3


@pytest.mark.parametrize("change", ["none", "foreign", "terminal", "stale", "missing", "past"])
async def test_cancel_rechecks_target(test_db, change):
    user = make_user()
    svc = AppointmentService(test_db)
    target = await svc.create(user, future_local(9), None)
    intent = request("cancel", target=target)
    asked = future_local(8)
    if change == "terminal":
        await svc.cancel(user, str(target.id))
    elif change == "stale":
        intent["previous_at"] = moment(future_local(10))
    elif change == "missing":
        intent["target_id"] = "missing"
    elif change == "foreign":
        user = user.model_copy(update={"id": make_user().id, "role": "admin"})
    elif change == "past":
        asked = future_local(10)
    result = await validate(test_db, user, intent, asked_at=asked)
    if change == "none":
        assert result["status"] == "valid"
        assert result["start_at"] == result["previous_at"] == future_local(9).isoformat()
    else:
        assert result == {"status": "invalid", "invalid_fields": ["target_id"],
                          "invalid_service_ids": [], "held_reason": None, "nearest": []}


async def test_invalid_kept_service_requires_replacement(test_db):
    await seed_services(test_db)
    user = make_user()
    target = await AppointmentService(test_db).create(
        user, future_local(9), None, service_ids=["toc-nhuom"])
    await test_db.services.update_one({"id": "toc-nhuom"}, {"$set": {"active": False}})
    intent = request("move", target=target)
    result = await validate(test_db, user, intent)
    assert result["invalid_service_ids"] == ["toc-nhuom"]
    updated = BookingIntentController.apply_invalidations(intent, result)
    assert updated["asks"] == BookingIntentController.missing(updated) == ["service"]
    updated["expires_at"] = future_local(8, 30).isoformat()
    common = {"user_id": str(user.id), "asked_at": future_local(8)}
    waiting = apply(mutation("continue", "move"), intent=updated, artifacts=[], **common)["booking_intent"]
    assert waiting["asks"] == ["service"]
    artifacts = [artifact("service", [get_service_result("nail-son-gel")], purpose="catalog")]
    repaired = apply(mutation("continue", "move", service_action="set", service_ids=["nail-son-gel"]),
                     intent=waiting, artifacts=artifacts, **common)["booking_intent"]
    assert repaired["asks"] == []
    assert (await validate(test_db, user, repaired))["duration_minutes"] == 45


@pytest.mark.parametrize("at,asked,valid", [
    (future_local(8, 15), future_local(8, 15), False),
    (future_local(8), future_local(8, 15), False),
    (future_local(16, 7), future_local(8), False),
    (future_local(18), future_local(8), True),
    (future_local(18, 15), future_local(8), False),
])
async def test_fixed_window_grid_and_future(test_db, at, asked, valid):
    await seed_services(test_db)
    result = await validate(test_db, make_user(), request(at=at, ids=["toc-nhuom"]), asked_at=asked)
    if valid:
        assert (result["status"], result["duration_minutes"]) == ("valid", 120)
    else:
        assert result["invalid_fields"] == ["held"]
        assert len(result["nearest"]) <= 3


async def test_shop_hours_reloaded_from_database(test_db, monkeypatch):
    await ShopService(test_db).set_hours("08:00", "19:00", [])
    cached = await ShopService(test_db).get_hours()
    # Simulate a cache hit for the previous configuration.
    async def stale_hours(self):
        return cached
    monkeypatch.setattr(ShopService, "get_hours", stale_hours)
    await test_db.shop_hours.update_one({"_id": "singleton"}, {"$set": {
        "closed_days": [(future_local(14).weekday() + 1) % 7],
    }})
    result = await validate(test_db, make_user(), request())
    assert result["invalid_fields"] == ["held"]
    assert result["nearest"] == []
    with pytest.raises(OutsideShopHoursError):
        await AppointmentService(test_db).create(make_user(), future_local(14), None)


async def test_legacy_keys_still_conflict_in_validation(test_db):
    svc = AppointmentService(test_db)
    appt = await svc.create(make_user(), future_local(13), None)
    # Legacy slot key 07:45Z is 14:45 at the salon.
    await test_db.appointments.update_one({"_id": appt.id}, {"$push": {"slot_keys": "2099-08-07T07:45"}})
    result = await validate(test_db, make_user(), request(at=future_local(14)))
    assert result["invalid_fields"] == ["held"]
    assert (await validate(test_db, make_user(), request(at=future_local(15))))["status"] == "valid"


async def test_booking_window_cannot_cross_daily_closing_time(test_db):
    await ShopService(test_db).set_hours("00:00", "23:59", [])
    result = await validate(test_db, make_user(), request(at=future_local(23, 15)))
    assert result["status"] == "invalid"
    assert result["invalid_fields"] == ["held"]


async def test_move_retains_active_inherited_services(test_db):
    await seed_services(test_db)
    user = make_user()
    target = await AppointmentService(test_db).create(
        user, future_local(9), None, service_ids=["toc-goi-say", "toc-nhuom", "nail-son-gel"])
    await test_db.services.update_one({"id": "toc-nhuom"}, {"$set": {"active": False}})
    intent = request("move", target=target)
    invalid = await validate(test_db, user, intent)
    assert invalid["invalid_service_ids"] == ["toc-nhuom"]
    updated = BookingIntentController.apply_invalidations(intent, invalid)
    assert updated == {**intent, "service_ids": ["toc-goi-say", "nail-son-gel"]}
    validated = await validate(test_db, user, updated)
    assert (validated["service_ids"], validated["duration_minutes"]) == (updated["service_ids"], 75)
