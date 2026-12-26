import json
from datetime import datetime
from pathlib import Path

import pytest
from bson import ObjectId
from pydantic import ValidationError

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


async def test_service_inherits_base_document_without_slug():
    svc = Service(
        category="nail",
        name="Test",
        price_min=10000,
        price_max=10000,
        duration_minutes=30,
    )
    assert not hasattr(svc, "slug")
    assert "slug" not in svc.model_dump()
    assert isinstance(svc.id, ObjectId)
    assert canonical_service_id(str(svc.id).upper()) == str(svc.id)
    assert canonical_service_id("not-an-oid") == "not-an-oid"


async def test_admin_crud_via_repository_validates_and_strips_id(test_db):
    repo = ServiceRepository(test_db)

    s1 = await repo.create(
        {
            "category": "nail",
            "name": "A",
            "price_min": 50000,
            "price_max": 50000,
            "duration_minutes": 30,
        }
    )
    s2 = await repo.create(
        {
            "category": "nail",
            "name": "B",
            "price_min": 60000,
            "price_max": 60000,
            "duration_minutes": 30,
        }
    )

    raw1 = await test_db["services"].find_one({"_id": s1.id})
    raw2 = await test_db["services"].find_one({"_id": s2.id})
    assert raw1 is not None and "slug" not in raw1 and "id" not in raw1
    assert raw2 is not None and "slug" not in raw2 and "id" not in raw2

    dumped = Service(
        category="nail",
        name="C",
        price_min=70000,
        price_max=70000,
        duration_minutes=30,
    ).model_dump()
    s3 = await repo.create(dumped)
    raw3 = await test_db["services"].find_one({"_id": s3.id})
    assert raw3 is not None and "id" not in raw3 and "slug" not in raw3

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
        str(s1.id), {"price_min": 60000, "price_max": 60000}
    )
    assert updated is not None
    assert updated.price_min == 60000
    raw_updated = await test_db["services"].find_one({"_id": s1.id})
    assert raw_updated is not None and "slug" not in raw_updated and "id" not in raw_updated

    with pytest.raises(ValidationError):
        await repo.update(str(s1.id), {"price_min": 999999})
    still_s1 = await repo.get_by_id(str(s1.id))
    assert still_s1 is not None and still_s1.price_min == 60000

    found = await repo.find_by_name("A")
    assert found is not None and found.id == s1.id
    assert await repo.find_by_name("Không có") is None

    assert await repo.delete(str(s1.id)) is True
    assert await repo.get_by_id(str(s1.id)) is None


async def test_get_many_keeps_order_and_rejects_unknown(test_db):
    catalog, ids = await _seeded(test_db)

    result = await catalog.get_many([ids["Nhuộm"], ids["Sơn gel"]])

    assert [str(s.id) for s in result] == [ids["Nhuộm"], ids["Sơn gel"]]
    with pytest.raises(UnknownServiceError):
        await catalog.get_many(["x"])


async def test_duration_for_sums_and_defaults(test_db):
    catalog, ids = await _seeded(test_db)

    assert await catalog.duration_for([ids["Sơn gel"], ids["Gội sấy"]]) == 75
    assert await catalog.duration_for([]) == settings.booking_slot_minutes


async def test_price_range_sums(test_db):
    catalog, ids = await _seeded(test_db)

    assert await catalog.price_range([ids["Sơn gel"], ids["Gội sấy"]]) == (
        170000,
        250000,
    )


@pytest.mark.parametrize(
    "text, names",
    [
        ("sơn gel", ["Sơn gel"]),
        ("son gel", ["Sơn gel"]),
        ("nhuộm tóc", ["Nhuộm"]),
        ("NHUỘM", ["Nhuộm"]),
        ("xăm", []),
        # Live try 15/11 (L4b): "cắt tóc" names neither haircut in full.
        ("cắt tóc", ["Cắt tóc nữ", "Cắt tóc nam"]),
        ("cắt tóc nam", ["Cắt tóc nam"]),
        ("cắt tóc nữ", ["Cắt tóc nữ"]),
        # Residual R1: one alias match is one service — no extra question.
        ("hấp dầu", ["Hấp dầu, phục hồi"]),
        ("gội đầu", ["Gội sấy"]),
        ("đắp bột", ["Úp móng / đắp bột"]),
        ("sửa móng", ["Cắt da, sửa móng"]),
        ("sơn móng tay", []),
    ],
)
async def test_search_table(test_db, text, names):
    catalog, ids = await _seeded(test_db)

    result = await catalog.search(text)

    assert sorted(str(s.id) for s in result) == sorted(ids[name] for name in names)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("sơn thường", [("Sơn thường", "full")]),
        ("son thuong", [("Sơn thường", "full")]),
        ("sơn móng thường", [("Sơn thường", "full")]),
        ("sơn móng tay", []),
        ("son mong tay", []),
        ("chị muốn làm móng", []),
        ("làm móng", []),
        ("móng tay", []),
        ("sơn gel", [("Sơn gel", "full")]),
        ("son gel", [("Sơn gel", "full")]),
        ("sơn móng gel", [("Sơn gel", "full")]),
        ("gel", [("Sơn gel", "partial")]),
        ("cắt tóc", [("Cắt tóc nam", "partial"), ("Cắt tóc nữ", "partial")]),
        ("cat toc", [("Cắt tóc nam", "partial"), ("Cắt tóc nữ", "partial")]),
        ("cắt tóc nam", [("Cắt tóc nam", "full")]),
        ("hấp dầu", [("Hấp dầu, phục hồi", "full")]),
        ("phục hồi", [("Hấp dầu, phục hồi", "full")]),
        ("úp móng", [("Úp móng / đắp bột", "full")]),
        ("cắt da", [("Cắt da, sửa móng", "full")]),
        ("móng chân", [("Chăm sóc móng chân", "partial")]),
        ("gội", [("Gội sấy", "partial")]),
        ("sơn thường và cắt tóc nữ", [("Sơn thường", "full"), ("Cắt tóc nữ", "full")]),
        ("   /// , ", []),
    ],
)
async def test_search_with_match_whole_word_diacritics_and_precedence(test_db, text, expected):
    catalog, _ = await _seeded(test_db)

    hits = await catalog.search_with_match(text)

    assert [(svc.name, level) for svc, level in hits] == expected


async def test_search_accented_query_does_not_strip_unaccented_words(test_db):
    catalog, _ = await _seeded(test_db)
    await catalog.upsert_many([
        _service(category="nail", name="Đá", aliases=[], price_min=20000, price_max=20000),
    ])

    hits = await catalog.search_with_match("cắt da tay")

    assert [(svc.name, level) for svc, level in hits] == [("Cắt da, sửa móng", "full")]


async def test_inactive_service_hidden_from_search_but_readable_by_get(test_db):
    catalog, _ = await _seeded(test_db)
    inactive = _service(
        name="Tẩy trắng móng",
        aliases=["tẩy trắng"],
        active=False,
    )
    inserted = await catalog.upsert_many([inactive])

    assert await catalog.search("tẩy trắng") == []
    got = await catalog.get(inserted["Tẩy trắng móng"])
    assert got is not None
    assert got.active is False


async def test_seed_is_idempotent_with_zero_slugs(test_db):
    _, ids1 = await _seeded(test_db)
    first_count = await test_db["services"].count_documents({})

    _, ids2 = await _seeded(test_db)
    second_count = await test_db["services"].count_documents({})

    assert first_count == second_count == 11
    assert ids1 == ids2
    assert await test_db["services"].count_documents({"slug": {"$exists": True}}) == 0
    assert "uniq_service_slug" not in await test_db["services"].index_information()


async def test_upsert_many_matches_category_and_name_and_respects_overwrite_flag(test_db):
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    services = [Service(**row) for row in raw]
    catalog = ServiceCatalogService(test_db)

    ids1 = await catalog.upsert_many(services)
    assert len(ids1) == 11
    assert all(ObjectId.is_valid(v) for v in ids1.values())
    assert await test_db["services"].count_documents({"slug": {"$exists": True}}) == 0

    await catalog.repo.update(
        ids1["Sơn gel"],
        {"price_min": 200000, "price_max": 250000, "active": False},
    )

    ids2 = await catalog.upsert_many(services)
    assert ids2 == ids1
    gel2 = await catalog.get(ids1["Sơn gel"])
    assert gel2 is not None
    assert gel2.price_min == 200000
    assert gel2.active is False

    ids3 = await catalog.upsert_many(services, overwrite=True)
    assert ids3 == ids1
    gel3 = await catalog.get(ids1["Sơn gel"])
    assert gel3 is not None
    assert gel3.price_min == 120000
    assert gel3.active is True

    # Same name in a different category creates a distinct document rather than overwriting.
    await catalog.upsert_many([
        _service(category="nail", name="Combo VIP", price_min=100000, price_max=100000),
        _service(category="toc", name="Combo VIP", price_min=200000, price_max=200000),
    ])
    assert await test_db["services"].count_documents({"name": "Combo VIP"}) == 2


async def test_lookup_rejects_legacy_slugs_normalizes_uppercase_oid_and_sorts_active(
    test_db,
):
    catalog, ids = await _seeded(test_db)

    assert await catalog.get("nail-son-gel") is None
    with pytest.raises(UnknownServiceError):
        await catalog.get_many(["nail-son-gel"])

    gel_id = ids["Sơn gel"]
    got = await catalog.get_many([gel_id.upper()])
    assert len(got) == 1
    assert str(got[0].id) == gel_id

    by_name = await catalog.get_by_name("Sơn gel")
    assert by_name is not None and str(by_name.id) == gel_id
    assert await catalog.get_by_name("nail-son-gel") is None

    listed = await catalog.list()
    assert [(s.category, s.name) for s in listed] == sorted(
        (s.category, s.name) for s in listed
    )


async def test_duration_for_rejects_inactive_service_by_default(test_db):
    catalog, ids = await _seeded(test_db)
    sid = ids["Sơn gel"]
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
    await test_db["services"].create_index(
        "slug",
        unique=True,
        name="uniq_service_slug",
        partialFilterExpression={"slug": {"$type": "string"}},
    )
    with pytest.raises(RuntimeError):
        await verify_service_schema_migrated(test_db)

    assert await drop_legacy_service_id_index(test_db) is True
    assert await drop_legacy_service_id_index(test_db) is False
    indexes = await test_db["services"].index_information()
    assert "id_1" not in indexes
    assert "uniq_service_slug" not in indexes

    await test_db["services"].insert_one({"id": "legacy"})
    with pytest.raises(RuntimeError):
        await verify_service_schema_migrated(test_db)


async def test_describe_appointments_is_fail_soft_and_canonicalizes_uppercase_oid(
    test_db,
):
    catalog, ids = await _seeded(test_db)
    gel_id = ids["Sơn gel"]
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
    gel_id = ids["Sơn gel"]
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
