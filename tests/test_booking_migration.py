"""Cutover against the fixture replica set. Collection contents and indexes are observable."""
from datetime import timedelta

from bson import ObjectId

from app.core.clock import now_utc
from scripts.migrate_booking_proposals import migrate


async def seed(db, user, *origins, **extra):
    doc = {"_id": ObjectId(), "user_id": user, "status": "pending",
           "expires_at": now_utc() + timedelta(hours=1), **extra}
    await db.proposals.insert_one(doc)
    for owner, thread in origins:
        await db.salon_turns.insert_one({"user_id": owner, "thread_id": thread, "facts": [
            {"kind": "proposal", "proposal_id": str(doc["_id"])}]})
    return doc["_id"]


async def test_migration_owned_origins_and_idempotence(test_db):
    db = test_db
    user, thread = "owner", str(ObjectId())
    await db.conversation_threads.insert_one({"_id": ObjectId(thread), "user_id": user})
    owned = await seed(db, user, (user, thread), ("other", "foreign"))
    none = await seed(db, user, ("other", thread))
    foreign_thread = (await db.conversation_threads.insert_one({"user_id": "other"})).inserted_id
    wrong_owner = await seed(db, user, (user, str(foreign_thread)))
    dangling = await seed(db, user, (user, str(ObjectId())))
    invalid = await seed(db, user, (user, "not-a-thread-id"))
    ambiguous = await seed(db, user, (user, thread), (user, thread))
    past = await seed(db, user, (user, thread), expires_at=now_utc() - timedelta(minutes=1))
    history = await seed(db, user, status="approved")
    # The kind and proposal_id must belong to the same fact.
    await db.salon_turns.insert_one({"user_id": user, "thread_id": thread,
        "facts": [{"kind": "decision", "proposal_id": str(none)}, {"kind": "proposal"}]})
    before = await db.proposals.find().to_list(None)
    indexes = await db.proposals.index_information()
    dry = await migrate(db)
    assert (dry["backfill"], dry["expire"], dry["conflict"]) == (1, 6, 0)
    assert before == await db.proposals.find().to_list(None)
    assert indexes == await db.proposals.index_information()
    applied = await migrate(db, apply=True)
    assert applied["backfill"] == 1
    docs = {d["_id"]: d async for d in db.proposals.find()}
    assert docs[owned]["thread_id"] == thread and docs[owned]["status"] == "pending"
    assert all(docs[i]["status"] == "expired" for i in (none, ambiguous, past, wrong_owner, dangling, invalid))
    assert docs[history]["status"] == "approved"
    assert not any("assembly_key" in d for d in docs.values())
    again = await migrate(db, apply=True)
    assert (again["backfill"], again["expire"], again["conflict"]) == (0, 0, 0)
    assert docs == {d["_id"]: d async for d in db.proposals.find()}


async def test_conflicts_expire_before_unique_index(test_db):
    db = test_db
    await db.proposals.drop_index("uniq_pending_proposal_per_thread")
    user, thread = "owner", str(ObjectId())
    await db.conversation_threads.insert_one({"_id": ObjectId(thread), "user_id": user})
    ids = [await seed(db, user, (user, thread)), await seed(db, user, thread_id=thread),
           await seed(db, user, thread_id=thread)]
    dry = await migrate(db)
    assert dry["conflict"] == 1 and dry["expire"] == 3
    assert "uniq_pending_proposal_per_thread" not in await db.proposals.index_information()
    await migrate(db, apply=True)
    assert await db.proposals.count_documents({"_id": {"$in": ids}, "status": "expired"}) == 3
    indexes = await db.proposals.index_information()
    assert indexes["uniq_pending_proposal_per_thread"]["unique"]
    assert indexes["uniq_proposal_assembly"]["partialFilterExpression"] == {"assembly_key": {"$type": "string"}}
    assert not await db.appointments.count_documents({})


async def test_wrong_partial_index_blocks_apply_without_mutating_data(test_db):
    import pytest

    db = test_db
    name = "uniq_pending_proposal_per_thread"
    await db.proposals.drop_index(name)
    try:
        # Same keys and name, missing both uniqueness and the partial filter.
        await db.proposals.create_index([("user_id", 1), ("thread_id", 1)], name=name)
        await seed(db, "owner")
        before = await db.proposals.find().to_list(None)
        for apply in (False, True):
            with pytest.raises(ValueError, match=name):
                await migrate(db, apply=apply)
        assert await db.proposals.find().to_list(None) == before
    finally:
        await db.proposals.drop_index(name)
        from app.infrastructure.database import ensure_proposal_indexes
        await ensure_proposal_indexes(db)


async def test_write_fence_leaves_a_concurrent_decision_intact(test_db, monkeypatch):
    """Inject another worker's decision between the scan and transaction."""
    import pytest

    from scripts import migrate_booking_proposals as migration

    db = test_db
    target = await seed(db, "owner", ("owner", str(ObjectId())))
    origin = migration._origin

    async def racing_origin(database, doc, *, session=None):
        thread = await origin(database, doc, session=session)
        if session is None:
            await db.proposals.update_one({"_id": target}, {"$set": {"status": "approved"}})
        return thread

    monkeypatch.setattr(migration, "_origin", racing_origin)
    with pytest.raises(RuntimeError, match="changed"):
        await migrate(db, apply=True)
    saved = await db.proposals.find_one({"_id": target})
    assert saved["status"] == "approved" and "thread_id" not in saved


async def test_collision_preserves_new_writer_records(test_db):
    db = test_db
    thread = (await db.conversation_threads.insert_one({"user_id": "owner"})).inserted_id
    native = await seed(db, "owner", thread_id=str(thread), assembly_key="native")
    legacy = await seed(db, "owner", ("owner", str(thread)))
    before = await db.proposals.find_one({"_id": native})
    counts = await migrate(db, apply=True)
    assert counts["conflict"] == counts["expire"] == counts["skip"] == 1
    assert await db.proposals.find_one({"_id": native}) == before
    assert (await db.proposals.find_one({"_id": legacy}))["status"] == "expired"
