"""Scope pre-cutover pending proposals and verify writer indexes on the named DB."""
import argparse
import asyncio
import json
from collections import defaultdict
from datetime import datetime

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from app.core.clock import now_utc
from app.core.config import settings
from app.infrastructure.database import PROPOSAL_INDEXES, ensure_proposal_indexes


async def _owned(db, user_id, thread, *, session=None):
    if not isinstance(thread, str) or not ObjectId.is_valid(thread):
        return False
    return await db.conversation_threads.find_one(
        {"_id": ObjectId(thread), "user_id": user_id}, {"_id": 1}, session=session)


async def _origin_rows(db, doc, *, session=None):
    return await db.salon_turns.find({
        "user_id": doc["user_id"],
        "facts": {"$elemMatch": {"kind": "proposal", "proposal_id": str(doc["_id"])}},
    }, {"thread_id": 1}, session=session).to_list(None)


async def _origin(db, doc, *, session=None):
    rows = await _origin_rows(db, doc, session=session)
    if len(rows) == 1 and await _owned(db, doc["user_id"], rows[0].get("thread_id"), session=session):
        return rows[0]["thread_id"]
    return None


async def _validate_scope(db, doc, *, session=None):
    thread = doc["thread_id"]
    if not await _owned(db, doc["user_id"], thread, session=session):
        raise ValueError(f"Legacy proposal {doc['_id']} has an unowned or invalid thread {thread}")
    rows = await _origin_rows(db, doc, session=session)
    # The ledger TTL can remove all evidence. Any surviving evidence must
    # uniquely corroborate the already-owned scope.
    if rows and (len(rows) != 1 or rows[0].get("thread_id") != thread):
        raise ValueError(f"Legacy proposal {doc['_id']} thread {thread} has inconsistent origin rows {rows}")


def _server_options(index):
    return {k: v for k, v in index.items() if k not in {"v", "ns", "background"}}


async def _check_indexes(db, *, required=False):
    actual = await db.proposals.index_information()
    for model in PROPOSAL_INDEXES:
        definition = dict(model.document)
        name = definition.pop("name")
        definition["key"] = list(definition["key"].items())
        found = actual.get(name)
        if found is None:
            alias = next((other for other, index in actual.items() if _server_options(index) == definition), None)
            if alias:
                raise ValueError(f"{db.name}.proposals index {name} already exists under name {alias}")
            state = "missing"
        else:
            # Mongo supplies its own index version. Compare all behavioral options,
            # including ordered keys, uniqueness, partial filters and any unexpected TTL.
            options = _server_options(found)
            state = "verified" if options == definition else "mismatch"
        print(f"{db.name}.proposals {name}={state} expected={json.dumps(definition)}")
        if state == "mismatch" or (required and state == "missing"):
            raise ValueError(f"{db.name}.proposals index {name}: {state}; actual={found}")


async def _check_unique_keys(db, updates):
    conflict = False
    for model in PROPOSAL_INDEXES:
        index = model.document
        if not index.get("unique") or index["name"] == "uniq_pending_proposal_per_thread":
            continue
        # Mongo treats absent compound components as null. Name group fields
        # by position because indexed paths can include dots.
        key = {f"k{i}": {"$ifNull": [f"${path}", None]} for i, path in enumerate(index["key"])}
        pipeline = [{"$match": index["partialFilterExpression"]},
                    {"$group": {"_id": key, "ids": {"$push": "$_id"}, "count": {"$sum": 1}}},
                    {"$match": {"count": {"$gt": 1}}}]
        async for group in db.proposals.aggregate(pipeline, allowDiskUse=True):
            print(f"{db.name}.proposals {index['name']} conflict={group}")
            conflict = True
    # A backfill changes the compound recovery key even when all current keys are unique.
    for group in updates:
        for doc, patch in group:
            receipt = (doc.get("recovery") or {}).get("commit_turn_id")
            if "thread_id" not in patch or not isinstance(receipt, str):
                continue
            others = await db.proposals.distinct("_id", {
                "user_id": doc["user_id"], "thread_id": patch["thread_id"], "recovery.commit_turn_id": receipt})
            if others:
                print(f"{db.name}.proposals uniq_proposal_commit_turn projected conflict "
                      f"user={doc['user_id']} thread={patch['thread_id']} commit={receipt} ids={[doc['_id'], *others]}")
                conflict = True
    if conflict:
        raise ValueError("Proposal unique index conflicts require manual resolution before migration")


async def _write_group(db, group, origins, now):
    async def write(session):
        for doc, patch in group:
            if doc.get("thread_id") and not isinstance(doc.get("assembly_key"), str):
                await _validate_scope(db, doc, session=session)
            if doc["_id"] in origins and await _origin(db, doc, session=session) != origins[doc["_id"]]:
                raise RuntimeError("Proposal origin changed during migration; rerun after draining writers")
            if "thread_id" in patch and doc["expires_at"] <= now_utc():
                raise RuntimeError("Proposal expired since the scan; rerun migration")
            match = {key: doc.get(key) for key in (
                "_id", "user_id", "status", "expires_at", "thread_id", "assembly_key")}
            updated = await db.proposals.update_one(
                match, {"$set": {**patch, "updated_at": now}}, session=session)
            if updated.matched_count != 1:
                raise RuntimeError("Pending set changed during migration; rerun after draining writers")

    async with await db.client.start_session() as session:
        await session.with_transaction(write)


async def migrate(db, *, apply=False):
    await _check_indexes(db)
    now = now_utc()
    counts = {"backfill": 0, "expire": 0, "conflict": 0, "skip": 0}
    origins = {}
    scopes = defaultdict(list)
    updates = []
    counts["skip"] = await db.proposals.count_documents({"status": {"$ne": "pending"}})
    async for doc in db.proposals.find({"status": "pending"}):
        legacy = not isinstance(doc.get("assembly_key"), str)
        if legacy and doc.get("thread_id"):
            await _validate_scope(db, doc)
        expiry = doc.get("expires_at")
        if legacy and (not isinstance(expiry, datetime) or expiry <= now):
            updates.append([(doc, {"status": "expired"})])
            continue
        thread = doc.get("thread_id")
        if not thread and legacy:
            thread = await _origin(db, doc)
            origins[doc["_id"]] = thread
        if not thread:
            if not legacy:
                raise ValueError(f"Native proposal {doc['_id']} lacks a thread")
            updates.append([(doc, {"status": "expired"})])
        else:
            scopes[(doc["user_id"], thread)].append(doc)

    for (owner, thread), docs in scopes.items():
        if len(docs) > 1:
            counts["conflict"] += 1
            print(f"conflict user={owner} thread={thread} ids={[str(d['_id']) for d in docs]}")
            legacy = [d for d in docs if not isinstance(d.get("assembly_key"), str)]
            if len(docs) - len(legacy) > 1:
                raise ValueError(f"Multiple native pending proposals in {thread}; reconcile before cutover")
            updates.append([(d, {"status": "expired"}) for d in legacy])
            counts["skip"] += len(docs) - len(legacy)
        elif docs[0].get("thread_id") != thread:
            updates.append([(docs[0], {"thread_id": thread})])
        else:
            counts["skip"] += 1

    await _check_unique_keys(db, updates)
    for group in updates:
        if apply:
            # Expire all conflicting legacy rows atomically, including on a retry after a crash.
            await _write_group(db, group, origins, now)
        for _, patch in group:
            counts["expire" if "status" in patch else "backfill"] += 1
    if apply:
        await ensure_proposal_indexes(db)
        await _check_indexes(db, required=True)
    for name in ("proposals", "salon_turns", "waiting_sessions", "message_inbox"):
        indexes = await db[name].index_information()
        print(f"{db.name}.{name} indexes={sorted(indexes)}")
    print(("apply" if apply else "dry-run"), *(f"{k}={v}" for k, v in counts.items()))
    return counts


async def _main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    client = AsyncIOMotorClient(str(settings.mongo_uri), tz_aware=True)
    try:
        await migrate(client[args.db], apply=args.apply)
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(_main())
