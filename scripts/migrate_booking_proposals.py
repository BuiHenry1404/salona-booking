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


async def _origin(db, doc, *, session=None):
    rows = await db.salon_turns.find({
        "user_id": doc["user_id"],
        "facts": {"$elemMatch": {"kind": "proposal", "proposal_id": str(doc["_id"])}},
    }, {"thread_id": 1}, session=session).limit(2).to_list(2)
    if len(rows) == 1:
        thread = rows[0].get("thread_id")
        if isinstance(thread, str) and ObjectId.is_valid(thread):
            owned = await db.conversation_threads.find_one(
                {"_id": ObjectId(thread), "user_id": doc["user_id"]}, {"_id": 1}, session=session)
            if owned:
                return thread
    return None


async def _check_indexes(db, *, required=False):
    actual = await db.proposals.index_information()
    for model in PROPOSAL_INDEXES:
        definition = dict(model.document)
        name = definition.pop("name")
        definition["key"] = list(definition["key"].items())
        found = actual.get(name)
        if found is None:
            state = "missing"
        else:
            # Mongo supplies its own index version. Compare all behavioral options,
            # including ordered keys, uniqueness, partial filters and any unexpected TTL.
            options = {k: v for k, v in found.items() if k not in {"v", "ns", "background"}}
            state = "verified" if options == definition else "mismatch"
        print(f"{db.name}.proposals {name}={state} expected={json.dumps(definition)}")
        if state == "mismatch" or (required and state == "missing"):
            raise ValueError(f"{db.name}.proposals index {name}: {state}; actual={found}")


async def _write_group(db, group, origins, now):
    async def write(session):
        for doc, patch in group:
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
