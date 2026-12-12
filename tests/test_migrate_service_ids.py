"""Tests for scripts/migrate_service_ids.py (crash-safe Service ObjectId migration)."""

from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId

from app.infrastructure.database import verify_service_schema_migrated
from scripts.migrate_service_ids import MIGRATION_ID, migrate


def _now() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def _legacy_service(legacy_id: str, **extra) -> dict:
    doc = {
        "_id": ObjectId(),
        "id": legacy_id,
        "category": "nail",
        "name": f"Service {legacy_id}",
        "aliases": [],
        "price_min": 100_000,
        "price_max": 200_000,
        "duration_minutes": 60,
        "active": True,
    }
    doc.update(extra)
    return doc


def _appointment(service_ids: list[str], *, user_id: str = "u1") -> dict:
    now = _now()
    return {
        "_id": ObjectId(),
        "user_id": user_id,
        "service_ids": service_ids,
        "start_at": now + timedelta(days=1),
        "end_at": now + timedelta(days=1, hours=1),
        "slot_keys": [f"slot-{ObjectId()}"],
        "status": "booked",
        "created_at": now,
        "updated_at": now,
    }


def _proposal(
    *,
    status: str = "pending",
    service_ids: list[str] | None = None,
    recovery: dict | None = None,
    assembly_key: str | None = None,
    thread_id: str | None = None,
    user_id: str = "u1",
) -> dict:
    now = _now()
    return {
        "_id": ObjectId(),
        "user_id": user_id,
        "thread_id": thread_id or str(ObjectId()),
        "assembly_key": assembly_key or f"asm-{ObjectId()}",
        "recovery": recovery,
        "kind": "book",
        "start_at": now + timedelta(days=1),
        "duration_minutes": 60,
        "service_ids": service_ids if service_ids is not None else [],
        "status": status,
        "expires_at": now + timedelta(hours=1),
        "created_at": now,
        "updated_at": now,
    }


async def _setup_legacy_indexes(db) -> None:
    indexes = await db.services.index_information()
    if "uniq_service_slug" in indexes:
        await db.services.drop_index("uniq_service_slug")
    if "id_1" not in indexes:
        await db.services.create_index("id", unique=True, name="id_1")


@pytest.mark.asyncio
async def test_dry_run_makes_zero_mutations(test_db):
    await _setup_legacy_indexes(test_db)

    svc1 = _legacy_service("nail-son-gel")
    svc2 = _legacy_service("toc-nhuom")
    await test_db.services.insert_many([svc1, svc2])

    appt = _appointment(["nail-son-gel"])
    await test_db.appointments.insert_one(appt)

    pending_prop = _proposal(
        status="pending",
        service_ids=["nail-son-gel"],
        recovery=None,
        assembly_key="asm-pending-1",
        thread_id=str(ObjectId()),
    )
    approved_prop = _proposal(
        status="approved",
        service_ids=["toc-nhuom"],
        recovery={
            "request": {
                "service_ids": ["nail-son-gel"],
                "next_requests": [{"service_ids": ["toc-nhuom"]}],
            },
            "commit_turn_id": "turn-1",
        },
        assembly_key="asm-approved-1",
        thread_id=str(ObjectId()),
    )
    await test_db.proposals.insert_many([pending_prop, approved_prop])

    await test_db.checkpoints.insert_one({"thread_id": "t1", "checkpoint": {"v": 1}})
    await test_db.checkpoint_writes.insert_one({"thread_id": "t1", "task_id": "k1"})

    res = await migrate(test_db, apply=False)

    assert res == {
        "services": 2,
        "appointments": 1,
        "proposals": 2,
        "expired_pending": 1,
        "checkpoints_deleted": 1,
        "checkpoint_writes_deleted": 1,
        "unresolved": 0,
        "dropped_legacy_index": True,
        "resumed": False,
    }

    indexes = await test_db.services.index_information()
    assert "id_1" in indexes
    assert "uniq_service_slug" not in indexes

    raw_svcs = await test_db.services.find({}).to_list(None)
    assert all("id" in s and "slug" not in s for s in raw_svcs)

    raw_appt = await test_db.appointments.find_one({"_id": appt["_id"]})
    assert raw_appt["service_ids"] == ["nail-son-gel"]

    raw_pending = await test_db.proposals.find_one({"_id": pending_prop["_id"]})
    assert raw_pending["status"] == "pending"
    assert raw_pending["service_ids"] == ["nail-son-gel"]

    raw_approved = await test_db.proposals.find_one({"_id": approved_prop["_id"]})
    assert raw_approved["service_ids"] == ["toc-nhuom"]
    assert raw_approved["recovery"]["request"]["service_ids"] == ["nail-son-gel"]
    assert raw_approved["recovery"]["request"]["next_requests"][0]["service_ids"] == ["toc-nhuom"]
    assert raw_approved["assembly_key"] == "asm-approved-1"

    assert await test_db.checkpoints.count_documents({}) == 1
    assert await test_db.checkpoint_writes.count_documents({}) == 1
    assert await test_db.migrations.count_documents({}) == 0


@pytest.mark.asyncio
async def test_apply_migrates_all_collections_drops_legacy_index_and_is_strictly_idempotent(test_db):
    await _setup_legacy_indexes(test_db)

    old_created = _now() - timedelta(days=30)
    svc1 = _legacy_service("nail-son-gel")
    svc2 = _legacy_service("toc-nhuom", created_at=old_created)
    await test_db.services.insert_many([svc1, svc2])

    appt = _appointment(["nail-son-gel"])
    await test_db.appointments.insert_one(appt)

    pending_prop = _proposal(
        status="pending",
        service_ids=["nail-son-gel"],
        recovery=None,
        assembly_key="asm-pending-1",
        thread_id=str(ObjectId()),
    )
    approved_prop = _proposal(
        status="approved",
        service_ids=["toc-nhuom"],
        recovery={
            "request": {
                "service_ids": ["nail-son-gel"],
                "next_requests": [{"service_ids": ["toc-nhuom"]}],
            },
            "commit_turn_id": "turn-1",
        },
        assembly_key="asm-approved-1",
        thread_id=str(ObjectId()),
    )
    await test_db.proposals.insert_many([pending_prop, approved_prop])

    await test_db.checkpoints.insert_one({"thread_id": "t1", "checkpoint": {"v": 1}})
    await test_db.checkpoint_writes.insert_one({"thread_id": "t1", "task_id": "k1"})

    res1 = await migrate(test_db, apply=True)

    assert res1 == {
        "services": 2,
        "appointments": 1,
        "proposals": 2,
        "expired_pending": 1,
        "checkpoints_deleted": 1,
        "checkpoint_writes_deleted": 1,
        "unresolved": 0,
        "dropped_legacy_index": True,
        "resumed": False,
    }

    indexes = await test_db.services.index_information()
    assert "id_1" not in indexes
    assert "uniq_service_slug" not in indexes
    assert "active_1" in indexes
    await verify_service_schema_migrated(test_db)

    migrated_svc1 = await test_db.services.find_one({"_id": svc1["_id"]})
    migrated_svc2 = await test_db.services.find_one({"_id": svc2["_id"]})
    assert "slug" not in migrated_svc1
    assert "id" not in migrated_svc1
    assert migrated_svc1["created_at"] is not None
    assert migrated_svc1["updated_at"] is not None
    assert "slug" not in migrated_svc2
    assert "id" not in migrated_svc2
    assert migrated_svc2["created_at"] == old_created
    assert migrated_svc2["updated_at"] is not None

    migrated_appt = await test_db.appointments.find_one({"_id": appt["_id"]})
    assert migrated_appt["service_ids"] == [str(svc1["_id"])]

    migrated_pending = await test_db.proposals.find_one({"_id": pending_prop["_id"]})
    assert migrated_pending["status"] == "expired"
    assert migrated_pending["service_ids"] == [str(svc1["_id"])]

    migrated_approved = await test_db.proposals.find_one({"_id": approved_prop["_id"]})
    assert migrated_approved["service_ids"] == [str(svc2["_id"])]
    assert migrated_approved["recovery"]["request"]["service_ids"] == [str(svc1["_id"])]
    assert migrated_approved["recovery"]["request"]["next_requests"][0]["service_ids"] == [
        str(svc2["_id"])
    ]
    assert migrated_approved["assembly_key"] == "asm-approved-1"

    assert await test_db.checkpoints.count_documents({}) == 0
    assert await test_db.checkpoint_writes.count_documents({}) == 0

    marker = await test_db.migrations.find_one({"_id": MIGRATION_ID})
    assert marker is not None
    assert marker["status"] == "completed"

    # Insert post-cutover services without `slug` and new ephemeral state
    now = _now()
    await test_db.services.insert_many(
        [
            {
                "_id": ObjectId(),
                "category": "nail",
                "name": "Custom 1",
                "aliases": [],
                "price_min": 50_000,
                "price_max": 100_000,
                "duration_minutes": 30,
                "active": True,
                "created_at": now,
                "updated_at": now,
            },
            {
                "_id": ObjectId(),
                "category": "toc",
                "name": "Custom 2",
                "aliases": [],
                "price_min": 50_000,
                "price_max": 100_000,
                "duration_minutes": 30,
                "active": True,
                "created_at": now,
                "updated_at": now,
            },
        ]
    )
    post_pending = _proposal(
        status="pending",
        service_ids=[str(svc1["_id"])],
        assembly_key="asm-post-1",
        thread_id=str(ObjectId()),
    )
    await test_db.proposals.insert_one(post_pending)
    await test_db.checkpoints.insert_one({"thread_id": "post-t1", "checkpoint": {"v": 2}})
    await test_db.checkpoint_writes.insert_one({"thread_id": "post-t1", "task_id": "post-k1"})

    expected_noop = {
        "services": 0,
        "appointments": 0,
        "proposals": 0,
        "expired_pending": 0,
        "checkpoints_deleted": 0,
        "checkpoint_writes_deleted": 0,
        "unresolved": 0,
        "dropped_legacy_index": False,
        "resumed": False,
    }
    res_dry = await migrate(test_db, apply=False)
    assert res_dry == expected_noop

    res2 = await migrate(test_db, apply=True)
    assert res2 == expected_noop

    still_pending = await test_db.proposals.find_one({"_id": post_pending["_id"]})
    assert still_pending["status"] == "pending"
    assert await test_db.checkpoints.count_documents({}) == 1
    assert await test_db.checkpoint_writes.count_documents({}) == 1


@pytest.mark.asyncio
async def test_preflight_guards_block_approving_incomplete_turns_conflicts_and_unresolved_ids(
    test_db,
):
    # 1. status == "approving" proposal -> ValueError before any writes
    svc = _legacy_service("nail-son-gel")
    await test_db.services.insert_one(svc)
    appt = _appointment(["nail-son-gel"])
    await test_db.appointments.insert_one(appt)
    pending = _proposal(status="pending", service_ids=["nail-son-gel"], thread_id=str(ObjectId()))
    approving = _proposal(
        status="approving", service_ids=["nail-son-gel"], thread_id=str(ObjectId())
    )
    await test_db.proposals.insert_many([pending, approving])
    await test_db.checkpoints.insert_one({"thread_id": "t1"})

    with pytest.raises(ValueError, match="approving"):
        await migrate(test_db, apply=True)

    # Confirm zero writes happened
    assert "id" in await test_db.services.find_one({"_id": svc["_id"]})
    assert (await test_db.proposals.find_one({"_id": pending["_id"]}))["status"] == "pending"
    assert await test_db.checkpoints.count_documents({}) == 1
    assert await test_db.migrations.count_documents({}) == 0

    # 2. Incomplete reserved salon_turns: missing "complete" AND explicit "complete": None
    await test_db.proposals.delete_one({"_id": approving["_id"]})
    await test_db.salon_turns.insert_one(
        {"turn_id": "t-missing", "request": {"action": "message"}}
    )
    with pytest.raises(ValueError, match="salon_turns"):
        await migrate(test_db, apply=True)

    await test_db.salon_turns.delete_many({})
    await test_db.salon_turns.insert_one(
        {"turn_id": "t1", "request": {"action": "message"}, "complete": None}
    )
    with pytest.raises(ValueError, match="salon_turns"):
        await migrate(test_db, apply=True)
    assert "id" in await test_db.services.find_one({"_id": svc["_id"]})
    assert await test_db.migrations.count_documents({}) == 0

    # Completed turn should not block
    await test_db.salon_turns.delete_many({})
    await test_db.salon_turns.insert_one(
        {"turn_id": "t-done", "request": {"action": "message"}, "complete": {"ok": True}}
    )

    # 3. Conflicting "id" vs "slug" on one service doc
    conflict_svc = _legacy_service("nail-son-gel", slug="different-slug")
    await test_db.services.delete_many({})
    await test_db.services.insert_one(conflict_svc)
    with pytest.raises(ValueError, match="conflict"):
        await migrate(test_db, apply=True)

    # 4. Duplicate slug across two service docs
    await test_db.services.delete_many({})
    await test_db.services.insert_many(
        [_legacy_service("dup-slug"), _legacy_service("dup-slug")]
    )
    with pytest.raises(ValueError, match="[Dd]uplicate"):
        await migrate(test_db, apply=True)

    # 5. Unresolved slug AND orphan 24-hex ObjectId
    await test_db.services.delete_many({})
    await test_db.services.insert_one(svc)
    await test_db.appointments.delete_many({})
    orphan_oid = str(ObjectId())
    bad_slug_appt = _appointment(["deleted-svc"])
    orphan_oid_appt = _appointment(["nail-son-gel", orphan_oid])
    await test_db.appointments.insert_many([bad_slug_appt, orphan_oid_appt])

    with pytest.raises(ValueError, match="[Uu]nresolved"):
        await migrate(test_db, apply=True, allow_unresolved=False)

    # Confirm zero writes before unresolved check failed
    assert "id" in await test_db.services.find_one({"_id": svc["_id"]})
    assert await test_db.migrations.count_documents({}) == 0

    # Succeeds when allow_unresolved=True, leaving unresolved IDs untouched
    res = await migrate(test_db, apply=True, allow_unresolved=True)
    assert res["unresolved"] == 2
    assert res["services"] == 1
    assert res["appointments"] == 1  # only orphan_oid_appt had a resolved change

    after_bad = await test_db.appointments.find_one({"_id": bad_slug_appt["_id"]})
    assert after_bad["service_ids"] == ["deleted-svc"]
    after_orphan = await test_db.appointments.find_one({"_id": orphan_oid_appt["_id"]})
    assert after_orphan["service_ids"] == [str(svc["_id"]), orphan_oid]


@pytest.mark.asyncio
async def test_crash_recovery_resumes_when_marker_is_in_progress(test_db):
    now = _now()
    # Simulate mid-migration crash under the crash-safe order:
    # - services still has "id" (since "id" is only unset AFTER appointments & proposals)
    # - legacy index id_1 (or uniq_service_slug) may still exist
    # - appointments & proposals still have legacy slugs
    # - pending proposal & stale checkpoints remain
    # - db.migrations marker stuck in "in_progress"
    await test_db.services.create_index("id", unique=True, name="id_1")
    svc_id = ObjectId()
    await test_db.services.insert_one(
        {
            "_id": svc_id,
            "id": "nail-son-gel",
            "category": "nail",
            "name": "Son gel",
            "aliases": [],
            "price_min": 100_000,
            "price_max": 200_000,
            "duration_minutes": 60,
            "active": True,
            "created_at": now,
            "updated_at": now,
        }
    )

    appt = _appointment(["nail-son-gel"])
    await test_db.appointments.insert_one(appt)

    pending_prop = _proposal(
        status="pending",
        service_ids=["nail-son-gel"],
        recovery=None,
        assembly_key="asm-crash-1",
        thread_id=str(ObjectId()),
    )
    await test_db.proposals.insert_one(pending_prop)
    await test_db.checkpoints.insert_one({"thread_id": "stale-t1"})
    await test_db.checkpoint_writes.insert_one({"thread_id": "stale-t1", "task_id": "w1"})

    await test_db.migrations.insert_one(
        {"_id": MIGRATION_ID, "status": "in_progress", "started_at": now}
    )

    res = await migrate(test_db, apply=True)

    assert res["resumed"] is True
    assert res["services"] == 1
    assert res["appointments"] == 1
    assert res["proposals"] == 1
    assert res["expired_pending"] == 1
    assert res["checkpoints_deleted"] == 1
    assert res["checkpoint_writes_deleted"] == 1
    assert res["unresolved"] == 0
    assert res["dropped_legacy_index"] is True

    migrated_svc = await test_db.services.find_one({"_id": svc_id})
    assert "id" not in migrated_svc and "slug" not in migrated_svc

    migrated_appt = await test_db.appointments.find_one({"_id": appt["_id"]})
    assert migrated_appt["service_ids"] == [str(svc_id)]

    migrated_prop = await test_db.proposals.find_one({"_id": pending_prop["_id"]})
    assert migrated_prop["status"] == "expired"
    assert migrated_prop["service_ids"] == [str(svc_id)]

    assert await test_db.checkpoints.count_documents({}) == 0
    assert await test_db.checkpoint_writes.count_documents({}) == 0

    indexes = await test_db.services.index_information()
    assert "id_1" not in indexes
    assert "uniq_service_slug" not in indexes

    marker = await test_db.migrations.find_one({"_id": MIGRATION_ID})
    assert marker["status"] == "completed"
    await verify_service_schema_migrated(test_db)


@pytest.mark.asyncio
async def test_strip_leftover_slugs_preserves_post_cutover_ephemeral_state(test_db):
    now = _now()
    await test_db.services.create_index(
        "slug",
        unique=True,
        name="uniq_service_slug",
        partialFilterExpression={"slug": {"$type": "string"}},
    )
    svc1_id = ObjectId()
    svc2_id = ObjectId()
    await test_db.services.insert_many(
        [
            {
                "_id": svc1_id,
                "slug": "nail-son-gel",
                "category": "nail",
                "name": "Sơn gel",
                "aliases": [],
                "price_min": 120_000,
                "price_max": 180_000,
                "duration_minutes": 45,
                "active": True,
                "created_at": now,
                "updated_at": now,
            },
            {
                "_id": svc2_id,
                "slug": None,
                "category": "toc",
                "name": "Custom",
                "aliases": [],
                "price_min": 50_000,
                "price_max": 100_000,
                "duration_minutes": 30,
                "active": True,
                "created_at": now,
                "updated_at": now,
            },
        ]
    )
    appt = _appointment([str(svc1_id)])
    await test_db.appointments.insert_one(appt)
    pending_prop = _proposal(
        status="pending",
        service_ids=[str(svc1_id)],
        assembly_key="asm-active-1",
        thread_id=str(ObjectId()),
    )
    await test_db.proposals.insert_one(pending_prop)
    await test_db.checkpoints.insert_one({"thread_id": "active-t1"})
    await test_db.checkpoint_writes.insert_one({"thread_id": "active-t1", "task_id": "w1"})

    dry = await migrate(test_db, apply=False)
    assert dry == {
        "services": 2,
        "appointments": 0,
        "proposals": 0,
        "expired_pending": 0,
        "checkpoints_deleted": 0,
        "checkpoint_writes_deleted": 0,
        "unresolved": 0,
        "dropped_legacy_index": True,
        "resumed": False,
    }

    applied = await migrate(test_db, apply=True)
    assert applied == dry

    indexes = await test_db.services.index_information()
    assert "uniq_service_slug" not in indexes
    assert "active_1" in indexes
    assert await test_db.services.count_documents({"slug": {"$exists": True}}) == 0

    # Existing _ids, appointments, active pending proposals & checkpoints are untouched.
    assert (await test_db.appointments.find_one({"_id": appt["_id"]}))["service_ids"] == [
        str(svc1_id)
    ]
    assert (await test_db.proposals.find_one({"_id": pending_prop["_id"]}))["status"] == "pending"
    assert await test_db.checkpoints.count_documents({}) == 1
    assert await test_db.checkpoint_writes.count_documents({}) == 1

    # Strictly idempotent on re-run.
    noop = await migrate(test_db, apply=True)
    assert noop == {
        "services": 0,
        "appointments": 0,
        "proposals": 0,
        "expired_pending": 0,
        "checkpoints_deleted": 0,
        "checkpoint_writes_deleted": 0,
        "unresolved": 0,
        "dropped_legacy_index": False,
        "resumed": False,
    }
