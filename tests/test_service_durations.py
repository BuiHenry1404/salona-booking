"""Service estimates and fixed appointment occupancy."""
from datetime import datetime, timedelta

import pytest

from app.core.clock import TZ, now_utc
from app.core.errors import SlotTakenError
from app.core.slots import slot_keys_for
from app.models.service import Service
from app.models.user import User
from app.services.appointment import AppointmentService
from app.services.auth import AuthService
from app.services.proposal import ProposalService
from app.services.service_catalog import ServiceCatalogService
from tests.proposal_fixtures import prepare_proposal

pytestmark = pytest.mark.asyncio


def make_user(phone="0912345678", name="Cô Lan"):
    return User(phone=phone, hashed_password="h", full_name=name, role="user")


def future_local(h, mi=0):
    return datetime(2099, 8, 7, h, mi, tzinfo=TZ)


def future_day():
    from datetime import date
    return date(2099, 8, 7)


async def seed_services(db) -> dict[str, str]:
    catalog = ServiceCatalogService(db)
    return await catalog.upsert_many([
        Service(slug="toc-nhuom", category="toc", name="Nhuộm", price_min=350000,
                price_max=700000, duration_minutes=120),
        Service(slug="nail-son-gel", category="nail", name="Sơn gel", price_min=120000,
                price_max=180000, duration_minutes=45),
        Service(slug="toc-goi-say", category="toc", name="Gội sấy", price_min=50000,
                price_max=70000, duration_minutes=30),
    ], overwrite=True)


def later():
    """Mốc của LƯỢT SAU — approve chỉ hợp lệ ở lượt sau lượt đề xuất."""
    return now_utc() + timedelta(seconds=5)


async def a_user(db, phone="0912345678", name="Cô Lan"):
    return await AuthService(db).create_user(phone, "matkhau123", name)


async def test_dye_booking_reserves_only_the_fixed_window(test_db):
    ids = await seed_services(test_db)
    svc = AppointmentService(test_db)
    appt = await svc.create(make_user(), future_local(15), note="nhuộm tóc",
                            service_ids=[ids["toc-nhuom"]])
    assert appt.duration_minutes == 120
    assert appt.service_ids == [ids["toc-nhuom"]]
    assert len(appt.slot_keys) == 4
    assert appt.slot_keys == slot_keys_for(appt.start_at, 60)


async def test_dye_blocks_a_nail_customer_inside_its_window(test_db):
    ids = await seed_services(test_db)
    svc = AppointmentService(test_db)
    await svc.create(make_user(), future_local(15), note="nhuộm tóc",
                     service_ids=[ids["toc-nhuom"]])
    other = make_user(phone="0938111222", name="Cô Hoa")
    with pytest.raises(SlotTakenError):
        await svc.create(other, future_local(15, 30), note=None)


async def test_no_service_uses_default_duration(test_db):
    await seed_services(test_db)
    svc = AppointmentService(test_db)
    appt = await svc.create(make_user(), future_local(15), note=None)
    from app.core.config import settings
    assert appt.duration_minutes == settings.booking_slot_minutes
    assert appt.service_ids == []


async def test_move_keeps_old_duration_without_service_ids(test_db):
    ids = await seed_services(test_db)
    svc = AppointmentService(test_db)
    user = make_user()
    appt = await svc.create(user, future_local(15), note="nhuộm tóc",
                            service_ids=[ids["toc-nhuom"]])
    await test_db.services.update_one({"slug": "toc-nhuom"}, {"$set": {"duration_minutes": 30}})
    moved = await svc.reschedule(user, str(appt.id), future_local(16), note=None)
    assert moved.slot_keys == slot_keys_for(future_local(16), 60)
    assert moved.duration_minutes == 120
    assert moved.service_ids == [ids["toc-nhuom"]]


async def test_move_with_service_ids_recomputes_duration(test_db):
    ids = await seed_services(test_db)
    svc = AppointmentService(test_db)
    user = make_user()
    appt = await svc.create(user, future_local(15), note="sơn gel",
                            service_ids=[ids["nail-son-gel"]])
    assert appt.duration_minutes == 45
    moved = await svc.reschedule(user, str(appt.id), future_local(16), note=None,
                                 service_ids=[ids["nail-son-gel"], ids["toc-nhuom"]])
    assert moved.duration_minutes == 165
    assert moved.service_ids == [ids["nail-son-gel"], ids["toc-nhuom"]]


async def test_closing_time_uses_booking_window_independently_of_estimate(test_db):
    ids = await seed_services(test_db)
    svc = AppointmentService(test_db)
    free = await svc.find_free_slots(future_day(), limit=200, duration_minutes=120)
    assert future_local(18, 15) not in free
    assert future_local(18) in free
    await svc.create(make_user(), future_local(18), None, service_ids=[ids["toc-nhuom"]])


async def test_proposal_create_computes_duration_from_services(test_db):
    ids = await seed_services(test_db)
    user = await a_user(test_db)
    p = await prepare_proposal(
        test_db, user, "book", future_local(15), thread_id="main",
        service_ids=[ids["toc-nhuom"]],
    )
    assert p.duration_minutes == 120
    assert p.service_ids == [ids["toc-nhuom"]]


async def test_approving_a_service_proposal_books_its_duration(test_db):
    ids = await seed_services(test_db)
    user = await a_user(test_db)
    proposals = ProposalService(test_db)
    p = await prepare_proposal(
        test_db, user, "book", future_local(15), thread_id="main",
        service_ids=[ids["toc-nhuom"]],
    )
    result = await proposals.approve(user, str(p.id), thread_id="main", turn_at=later())
    assert result.outcome == "approved"
    assert result.appointment.duration_minutes == 120
    assert result.appointment.service_ids == [ids["toc-nhuom"]]


@pytest.mark.parametrize("service_slug", ["nail-son-gel", "toc-nhuom"])
async def test_availability_and_index_agree_on_overlap_and_next_hour(test_db, service_slug):
    ids = await seed_services(test_db)
    svc = AppointmentService(test_db)
    owner, other = make_user(), make_user()
    appt = await svc.create(owner, future_local(14), None, service_ids=[ids[service_slug]])
    free = await svc.find_free_slots(future_day(), limit=100)
    assert future_local(14, 45) not in free
    assert future_local(15) in free
    assert (await svc.own_covering(owner, future_local(14, 45))).id == appt.id
    assert await svc.own_covering(owner, future_local(15)) is None
    with pytest.raises(SlotTakenError):
        await svc.create(other, future_local(14, 45), None)
    await svc.create(other, future_local(15), None)


async def test_existing_legacy_keys_drive_reads_and_writes(test_db):
    svc = AppointmentService(test_db)
    owner = make_user()
    appt = await svc.create(owner, future_local(14), None)
    # Historical record retains indexed keys beyond its current service estimate.
    await test_db.appointments.update_one({"_id": appt.id}, {
        "$set": {"slot_keys": slot_keys_for(appt.start_at, 120), "duration_minutes": 30},
    })
    free = await svc.find_free_slots(future_day(), limit=100)
    assert future_local(15, 45) not in free
    assert future_local(16) in free
    assert (await svc.own_covering(owner, future_local(15, 45))).id == appt.id
    with pytest.raises(SlotTakenError):
        await svc.create(make_user(), future_local(15, 45), None)


async def test_failed_overlapping_move_preserves_original_booking(test_db):
    ids = await seed_services(test_db)
    svc = AppointmentService(test_db)
    user = make_user()
    appt = await svc.create(user, future_local(9), None, service_ids=[ids["nail-son-gel"]])
    await svc.create(make_user(), future_local(10), None)
    with pytest.raises(SlotTakenError) as caught:
        await svc.reschedule(user, str(appt.id), future_local(9, 15), None)
    assert caught.value.message == SlotTakenError.message
    assert [a.id for a in await svc.upcoming_for(user)] == [appt.id]


async def test_move_with_same_start_recomputes_explicit_services(test_db):
    ids = await seed_services(test_db)
    user = make_user()
    svc = AppointmentService(test_db)
    original = await svc.create(user, future_local(9), None, service_ids=[ids["toc-nhuom"]])
    updated = await svc.reschedule(user, str(original.id), future_local(9), None,
                                   service_ids=[ids["nail-son-gel"]])
    assert updated.service_ids == [ids["nail-son-gel"]]
    assert updated.duration_minutes == 45
    assert [a.id for a in await svc.upcoming_for(user)] == [updated.id]


async def test_move_into_owners_other_booking_preserves_both(test_db):
    svc = AppointmentService(test_db)
    owner = make_user()
    first = await svc.create(owner, future_local(9), None)
    second = await svc.create(owner, future_local(11), None)
    with pytest.raises(SlotTakenError):
        await svc.reschedule(owner, str(first.id), future_local(11), None)
    assert [a.id for a in await svc.upcoming_for(owner)] == [first.id, second.id]


@pytest.mark.parametrize("selected_slugs,expected", [(None, 120), (["nail-son-gel"], 45)])
async def test_move_proposal_uses_the_checked_service_choice(test_db, selected_slugs, expected):
    ids = await seed_services(test_db)
    selected = [ids[slug] for slug in selected_slugs] if selected_slugs else None
    user = await a_user(test_db)
    old = await AppointmentService(test_db).create(
        user, future_local(10), None, service_ids=[ids["toc-nhuom"]])
    proposal = await prepare_proposal(test_db, user, "move", future_local(13), thread_id="a",
                                      target=old, service_ids=selected)
    doc = await test_db.proposals.find_one({"_id": proposal.id})
    assert doc["service_ids"] == selected
    assert doc["duration_minutes"] == expected
    assert doc["target_snapshot"]["start_at"] == old.start_at
    await test_db.services.update_many({}, {"$set": {"duration_minutes": 15}})
    result = await ProposalService(test_db).approve(user, str(proposal.id), thread_id="a", turn_at=later())
    assert result.outcome == "approved"
    assert result.appointment.duration_minutes == expected
    assert result.appointment.service_ids == (selected or [ids["toc-nhuom"]])
