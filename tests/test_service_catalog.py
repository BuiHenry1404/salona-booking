import json
from datetime import datetime
from pathlib import Path

import pytest
from bson import ObjectId
from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError

from app.core.clock import TZ
from app.core.config import settings
from app.core.errors import UnknownServiceError
from app.infrastructure.database import (
    drop_legacy_service_id_index,
    verify_service_schema_migrated,
)
from app.models.appointment import Appointment
from app.models.service import Service, canonical_service_id
from app.models.user import User
from app.repositories.service import ServiceRepository
from app.services.appointment import (
    AppointmentService,
    ServiceRef,
    describe_appointments,
)
from app.services.service_catalog import ServiceCatalogService
from app.services.shop import ShopService

DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "mock" / "services.json"


def _service(**overrides) -> Service:
    base = {
        "slug": "svc-test",
        "category": "nail",
        "name": "Dịch vụ test",
        "aliases": [],
        "price_min": 10000,
        "price_max": 10000,
        "duration_minutes": 30,
        "active": True,
    }
    base.update(overrides)
    return Service(**base)


async def _seeded(test_db) -> tuple[ServiceCatalogService, dict[str, str]]:
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    services = [Service(**row) for row in raw]
    catalog = ServiceCatalogService(test_db)
    ids = await catalog.upsert_many(services)
    return catalog, ids


async def test_service_rejects_duration_not_multiple_of_15():
    with pytest.raises(ValidationError):
        _service(duration_minutes=40)


async def test_service_inherits_base_document_and_normalizes_blank_slug():
    svc = Service(
        slug="  ",
        category="nail",
        name="Test",
        price_min=10000,
        price_max=10000,
        duration_minutes=30,
    )
    assert svc.slug is None
    assert isinstance(svc.id, ObjectId)
    assert canonical_service_id(str(svc.id).upper()) == str(svc.id)
    assert canonical_service_id("not-an-oid") == "not-an-oid"


async def test_admin_crud_via_repository_validates_normalizes_and_allows_null_slugs(test_db):
    repo = ServiceRepository(test_db)

    s1 = await repo.create(
        {
            "slug": "  ",
            "category": "nail",
            "name": "A",
            "price_min": 50000,
            "price_max": 50000,
            "duration_minutes": 30,
        }
    )
    s2 = await repo.create(
        {
            "slug": "",
            "category": "nail",
            "name": "B",
            "price_min": 60000,
            "price_max": 60000,
            "duration_minutes": 30,
        }
    )
    assert s1.slug is None
    assert s2.slug is None

    raw1 = await test_db["services"].find_one({"_id": s1.id})
    raw2 = await test_db["services"].find_one({"_id": s2.id})
    assert raw1 is not None and raw1["slug"] is None and "id" not in raw1
    assert raw2 is not None and raw2["slug"] is None and "id" not in raw2

    dumped = Service(
        slug="s1",
        category="nail",
        name="C",
        price_min=70000,
        price_max=70000,
        duration_minutes=30,
    ).model_dump()
    s3 = await repo.create(dumped)
    raw3 = await test_db["services"].find_one({"_id": s3.id})
    assert raw3 is not None and "id" not in raw3

    with pytest.raises(ValidationError):
        await repo.create(
            {
                "category": "nail",
                "name": "Bad",
                "price_min": 50000,
                "price_max": 50000,
                "duration_minutes": 40,
            }
        )
    assert await test_db["services"].count_documents({"name": "Bad"}) == 0

    updated = await repo.update(
        str(s1.id), {"slug": "  ", "price_min": 60000, "price_max": 60000}
    )
    assert updated is not None
    assert updated.slug is None
    assert updated.price_min == 60000
    raw_updated = await test_db["services"].find_one({"_id": s1.id})
    assert raw_updated is not None and raw_updated["slug"] is None and "id" not in raw_updated

    with pytest.raises(ValidationError):
        await repo.update(str(s1.id), {"price_min": 999999})
    still_s1 = await repo.get_by_id(str(s1.id))
    assert still_s1 is not None and still_s1.price_min == 60000

    with pytest.raises(DuplicateKeyError):
        await repo.create(
            {
                "slug": "s1",
                "category": "nail",
                "name": "Dup",
                "price_min": 50000,
                "price_max": 50000,
                "duration_minutes": 30,
            }
        )

    assert await repo.delete(str(s1.id)) is True
    assert await repo.get_by_id(str(s1.id)) is None


async def test_get_many_keeps_order_and_rejects_unknown(test_db):
    catalog, ids = await _seeded(test_db)

    result = await catalog.get_many([ids["toc-nhuom"], ids["nail-son-gel"]])

    assert [str(s.id) for s in result] == [ids["toc-nhuom"], ids["nail-son-gel"]]
    with pytest.raises(UnknownServiceError):
        await catalog.get_many(["x"])


async def test_duration_for_sums_and_defaults(test_db):
    catalog, ids = await _seeded(test_db)

    assert await catalog.duration_for([ids["nail-son-gel"], ids["toc-goi-say"]]) == 75
    assert await catalog.duration_for([]) == settings.booking_slot_minutes


async def test_price_range_sums(test_db):
    catalog, ids = await _seeded(test_db)

    assert await catalog.price_range([ids["nail-son-gel"], ids["toc-goi-say"]]) == (
        170000,
        250000,
    )


@pytest.mark.parametrize(
    "text, slugs",
    [
        ("sơn gel", ["nail-son-gel"]),
        ("son gel", ["nail-son-gel"]),
        ("nhuộm tóc", ["toc-nhuom"]),
        ("NHUỘM", ["toc-nhuom"]),
        ("xăm", []),
        # Live try 15/11 (L4b): "cắt tóc" names neither haircut in full.
        ("cắt tóc", ["toc-cat-nu", "toc-cat-nam"]),
        ("cắt tóc nam", ["toc-cat-nam"]),
        ("cắt tóc nữ", ["toc-cat-nu"]),
        # Residual R1: one alias match is one service — no extra question.
        ("hấp dầu", ["toc-hap-dau"]),
        ("gội đầu", ["toc-goi-say"]),
        ("đắp bột", ["nail-up-bot"]),
        ("sửa móng", ["nail-cat-da"]),
        ("sơn móng tay", ["nail-son-thuong"]),
    ],
)
async def test_search_table(test_db, text, slugs):
    catalog, ids = await _seeded(test_db)

    result = await catalog.search(text)

    assert sorted(str(s.id) for s in result) == sorted(ids[slug] for slug in slugs)


async def test_inactive_service_hidden_from_search_but_readable_by_get(test_db):
    catalog, _ = await _seeded(test_db)
    inactive = _service(
        slug="nail-tay-trang",
        name="Tẩy trắng móng",
        aliases=["tẩy trắng"],
        active=False,
    )
    inserted = await catalog.upsert_many([inactive])

    assert await catalog.search("tẩy trắng") == []
    got = await catalog.get(inserted["nail-tay-trang"])
    assert got is not None
    assert got.active is False


async def test_seed_is_idempotent(test_db):
    _, ids1 = await _seeded(test_db)
    first_count = await test_db["services"].count_documents({})

    _, ids2 = await _seeded(test_db)
    second_count = await test_db["services"].count_documents({})

    assert first_count == second_count == 11
    assert ids1 == ids2


async def test_upsert_many_preserves_oid_and_respects_overwrite_flag(test_db):
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    services = [Service(**row) for row in raw]
    catalog = ServiceCatalogService(test_db)

    ids1 = await catalog.upsert_many(services)
    assert len(ids1) == 11
    assert all(ObjectId.is_valid(v) for v in ids1.values())

    await catalog.repo.update(
        ids1["nail-son-gel"],
        {"price_min": 200000, "price_max": 250000, "active": False},
    )

    ids2 = await catalog.upsert_many(services)
    assert ids2 == ids1
    gel2 = await catalog.get(ids1["nail-son-gel"])
    assert gel2 is not None
    assert gel2.price_min == 200000
    assert gel2.active is False

    ids3 = await catalog.upsert_many(services, overwrite=True)
    assert ids3 == ids1
    gel3 = await catalog.get(ids1["nail-son-gel"])
    assert gel3 is not None
    assert gel3.price_min == 120000
    assert gel3.active is True


async def test_lookup_rejects_legacy_slugs_normalizes_uppercase_oid_and_sorts_active(
    test_db,
):
    catalog, ids = await _seeded(test_db)

    assert await catalog.get("nail-son-gel") is None
    with pytest.raises(UnknownServiceError):
        await catalog.get_many(["nail-son-gel"])

    gel_id = ids["nail-son-gel"]
    got = await catalog.get_many([gel_id.upper()])
    assert len(got) == 1
    assert str(got[0].id) == gel_id

    listed = await catalog.list()
    assert [(s.category, s.name) for s in listed] == sorted(
        (s.category, s.name) for s in listed
    )


async def test_duration_for_rejects_inactive_service_by_default(test_db):
    catalog, ids = await _seeded(test_db)
    sid = ids["nail-son-gel"]
    await catalog.repo.update(sid, {"active": False})

    with pytest.raises(UnknownServiceError):
        await catalog.duration_for([sid])

    assert (await catalog.get(sid)) is not None
    assert len(await catalog.get_many([sid])) == 1
    assert await catalog.duration_for([sid], active_only=False) == 45


async def test_verify_service_schema_migrated_and_drop_legacy_index(test_db):
    await verify_service_schema_migrated(test_db)
    assert await drop_legacy_service_id_index(test_db) is False

    await test_db["services"].create_index("id", unique=True)
    with pytest.raises(RuntimeError):
        await verify_service_schema_migrated(test_db)

    assert await drop_legacy_service_id_index(test_db) is True
    assert await drop_legacy_service_id_index(test_db) is False

    await test_db["services"].insert_one({"id": "legacy"})
    with pytest.raises(RuntimeError):
        await verify_service_schema_migrated(test_db)


async def test_describe_appointments_is_fail_soft_and_canonicalizes_uppercase_oid(
    test_db,
):
    catalog, ids = await _seeded(test_db)
    gel_id = ids["nail-son-gel"]
    appt = Appointment(
        user_id=str(ObjectId()),
        start_at=datetime(2099, 8, 7, 10, 0, tzinfo=TZ),
        duration_minutes=45,
        service_ids=[gel_id.upper(), str(ObjectId())],
    )

    details = await describe_appointments(catalog, [appt])

    assert len(details) == 1
    assert details[0].services == [ServiceRef(id=gel_id, name="Sơn gel")]


async def test_appointment_create_rejects_inactive_service_and_normalizes_uppercase_oid(
    test_db,
):
    catalog, ids = await _seeded(test_db)
    await ShopService(test_db).set_hours("08:00", "19:00", [])
    gel_id = ids["nail-son-gel"]
    user = User(phone="0912345678", hashed_password="h", full_name="Cô Lan")
    service = AppointmentService(test_db)

    appt = await service.create(
        user,
        datetime(2099, 8, 7, 10, 0, tzinfo=TZ),
        note=None,
        service_ids=[gel_id.upper()],
    )
    assert appt.service_ids == [gel_id]

    await catalog.repo.update(gel_id, {"active": False})
    with pytest.raises(UnknownServiceError):
        await service.create(
            user,
            datetime(2099, 8, 7, 14, 0, tzinfo=TZ),
            note=None,
            service_ids=[gel_id],
        )
