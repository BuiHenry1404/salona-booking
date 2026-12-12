"""Crash-safe, idempotent migration of Service primary keys from string slugs to ObjectId."""

import argparse
import asyncio
from typing import Any

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

from app.core.clock import now_utc
from app.core.config import settings
from app.infrastructure.database import (
    drop_legacy_service_id_index,
    ensure_indexes,
    verify_service_schema_migrated,
)

MIGRATION_ID = "2026-12-12-service-objectid"


def _rewrite_ids(
    sids: list[Any],
    slug_to_oid: dict[str, str],
    existing_oids: set[str],
) -> tuple[list[Any], bool, list[Any]]:
    new_sids: list[Any] = []
    unresolved: list[Any] = []
    changed = False
    for sid in sids:
        if isinstance(sid, str) and sid in slug_to_oid:
            target: Any = slug_to_oid[sid]
        elif isinstance(sid, str) and ObjectId.is_valid(sid) and str(ObjectId(sid)) in existing_oids:
            target = str(ObjectId(sid))
        else:
            target = sid
            unresolved.append(sid)
        if target != sid:
            changed = True
        new_sids.append(target)
    return new_sids, changed, unresolved


async def _has_legacy_id_index(db: AsyncIOMotorDatabase) -> bool:
    if "services" not in await db.list_collection_names():
        return False
    indexes = await db["services"].index_information()
    return any(list(info.get("key", [])) == [("id", 1)] for info in indexes.values())


async def _check_active_transactions(db: AsyncIOMotorDatabase) -> None:
    approving = await db.proposals.count_documents({"status": "approving"})
    if approving > 0:
        raise ValueError(f"Cannot migrate while {approving} proposal(s) are in status='approving'")
    incomplete_turns = await db.salon_turns.count_documents(
        {
            "request": {"$ne": None},
            "$or": [{"complete": {"$exists": False}}, {"complete": None}],
        }
    )
    if incomplete_turns > 0:
        raise ValueError(
            f"Cannot migrate while {incomplete_turns} reserved salon_turns are incomplete"
        )


async def _scan_services(
    db: AsyncIOMotorDatabase,
) -> tuple[dict[str, str], set[str], list[tuple[Any, str | None, bool]]]:
    slug_to_oid: dict[str, str] = {}
    existing_oids: set[str] = set()
    service_updates: list[tuple[Any, str | None, bool]] = []

    async for doc in db.services.find({}):
        oid_str = str(doc["_id"])
        existing_oids.add(oid_str)

        has_id = "id" in doc
        has_slug = "slug" in doc
        if has_id and has_slug and doc["id"] != doc["slug"]:
            raise ValueError(
                f"Service {oid_str} has conflicting id={doc['id']!r} and slug={doc['slug']!r}"
            )

        raw_slug = doc.get("id") if has_id else doc.get("slug")
        slug = raw_slug.strip() or None if isinstance(raw_slug, str) else raw_slug
        if isinstance(slug, str):
            if slug in slug_to_oid and slug_to_oid[slug] != oid_str:
                raise ValueError(
                    f"Duplicate service slug {slug!r} across {slug_to_oid[slug]} and {oid_str}"
                )
            slug_to_oid[slug] = oid_str

        if has_id:
            service_updates.append((doc["_id"], slug, doc.get("created_at") is None))

    return slug_to_oid, existing_oids, service_updates


async def _scan_appointments(
    db: AsyncIOMotorDatabase,
    slug_to_oid: dict[str, str],
    existing_oids: set[str],
    unresolved: list[tuple[str, str, Any]],
) -> list[tuple[Any, dict[str, Any]]]:
    updates: list[tuple[Any, dict[str, Any]]] = []
    async for doc in db.appointments.find({}, {"service_ids": 1}):
        sids = doc.get("service_ids")
        if not isinstance(sids, list) or not sids:
            continue
        new_sids, changed, bad = _rewrite_ids(sids, slug_to_oid, existing_oids)
        unresolved.extend(("appointments", str(doc["_id"]), sid) for sid in bad)
        if changed:
            updates.append((doc["_id"], {"service_ids": new_sids}))
    return updates


async def _scan_proposals(
    db: AsyncIOMotorDatabase,
    slug_to_oid: dict[str, str],
    existing_oids: set[str],
    unresolved: list[tuple[str, str, Any]],
) -> list[tuple[Any, dict[str, Any]]]:
    updates: list[tuple[Any, dict[str, Any]]] = []
    async for doc in db.proposals.find({}, {"service_ids": 1, "recovery": 1}):
        doc_id = str(doc["_id"])
        patch: dict[str, Any] = {}

        sids = doc.get("service_ids")
        if isinstance(sids, list) and sids:
            new_sids, changed, bad = _rewrite_ids(sids, slug_to_oid, existing_oids)
            unresolved.extend(("proposals", doc_id, sid) for sid in bad)
            if changed:
                patch["service_ids"] = new_sids

        recovery = doc.get("recovery") or {}
        if isinstance(recovery, dict):
            req = recovery.get("request") or {}
            if isinstance(req, dict):
                req_sids = req.get("service_ids")
                if isinstance(req_sids, list) and req_sids:
                    new_req_sids, changed, bad = _rewrite_ids(
                        req_sids, slug_to_oid, existing_oids
                    )
                    unresolved.extend(("proposals", doc_id, sid) for sid in bad)
                    if changed:
                        patch["recovery.request.service_ids"] = new_req_sids

                next_reqs = req.get("next_requests") or []
                if isinstance(next_reqs, list):
                    for idx, nr in enumerate(next_reqs):
                        if not isinstance(nr, dict):
                            continue
                        nr_sids = nr.get("service_ids")
                        if isinstance(nr_sids, list) and nr_sids:
                            new_nr_sids, changed, bad = _rewrite_ids(
                                nr_sids, slug_to_oid, existing_oids
                            )
                            unresolved.extend(("proposals", doc_id, sid) for sid in bad)
                            if changed:
                                patch[f"recovery.request.next_requests.{idx}.service_ids"] = (
                                    new_nr_sids
                                )

        if patch:
            updates.append((doc["_id"], patch))
    return updates


async def migrate(
    db: AsyncIOMotorDatabase,
    *,
    apply: bool = False,
    allow_unresolved: bool = False,
) -> dict[str, Any]:
    await _check_active_transactions(db)

    slug_to_oid, existing_oids, service_updates = await _scan_services(db)
    unresolved: list[tuple[str, str, Any]] = []
    appointment_updates = await _scan_appointments(db, slug_to_oid, existing_oids, unresolved)
    proposal_updates = await _scan_proposals(db, slug_to_oid, existing_oids, unresolved)

    if unresolved and not allow_unresolved:
        raise ValueError(
            f"Unresolved service IDs ({len(unresolved)}): {unresolved[:10]}"
        )
    if unresolved:
        for coll, doc_id, sid in unresolved:
            print(f"unresolved {coll} _id={doc_id} sid={sid!r}")

    legacy_index = await _has_legacy_id_index(db)
    marker = await db.migrations.find_one({"_id": MIGRATION_ID})
    resuming = bool(marker and marker.get("status") == "in_progress")
    has_legacy_work = bool(
        service_updates or appointment_updates or proposal_updates or legacy_index
    )
    will_cutover = has_legacy_work or resuming

    if will_cutover:
        if apply:
            now = now_utc()
            await db.migrations.update_one(
                {"_id": MIGRATION_ID},
                {"$set": {"status": "in_progress", "started_at": now}},
                upsert=True,
            )

            # Clean ephemeral state first so a mid-run crash cannot leave stale
            # slug-referencing checkpoints or pending proposals on resume.
            exp_res = await db.proposals.update_many(
                {"status": "pending"},
                {"$set": {"status": "expired", "updated_at": now}},
            )
            expired_pending = exp_res.modified_count
            cp_res = await db.checkpoints.delete_many({})
            checkpoints_deleted = cp_res.deleted_count
            cpw_res = await db.checkpoint_writes.delete_many({})
            checkpoint_writes_deleted = cpw_res.deleted_count

            dropped_legacy_index = await drop_legacy_service_id_index(db)

            for doc_id, slug, needs_created_at in service_updates:
                set_fields: dict[str, Any] = {"slug": slug, "updated_at": now}
                if needs_created_at:
                    set_fields["created_at"] = now
                await db.services.update_one(
                    {"_id": doc_id},
                    {"$set": set_fields, "$unset": {"id": ""}},
                )

            for doc_id, patch in appointment_updates:
                await db.appointments.update_one(
                    {"_id": doc_id},
                    {"$set": {**patch, "updated_at": now}},
                )

            for doc_id, patch in proposal_updates:
                await db.proposals.update_one(
                    {"_id": doc_id},
                    {"$set": {**patch, "updated_at": now}},
                )

            await ensure_indexes(db)
            await verify_service_schema_migrated(db)

            await db.migrations.update_one(
                {"_id": MIGRATION_ID},
                {"$set": {"status": "completed", "completed_at": now}},
            )
        else:
            expired_pending = await db.proposals.count_documents({"status": "pending"})
            checkpoints_deleted = await db.checkpoints.count_documents({})
            checkpoint_writes_deleted = await db.checkpoint_writes.count_documents({})
            dropped_legacy_index = legacy_index
    else:
        expired_pending = 0
        checkpoints_deleted = 0
        checkpoint_writes_deleted = 0
        dropped_legacy_index = False
        if apply:
            await ensure_indexes(db)

    result = {
        "services": len(service_updates),
        "appointments": len(appointment_updates),
        "proposals": len(proposal_updates),
        "expired_pending": expired_pending,
        "checkpoints_deleted": checkpoints_deleted,
        "checkpoint_writes_deleted": checkpoint_writes_deleted,
        "unresolved": len(unresolved),
        "dropped_legacy_index": dropped_legacy_index,
        "resumed": resuming,
    }
    mode = "apply" if apply else "dry-run"
    print(f"{db.name} {mode}", *(f"{k}={v}" for k, v in result.items()))
    return result


async def _main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--allow-unresolved", action="store_true")
    args = parser.parse_args()
    client = AsyncIOMotorClient(str(settings.mongo_uri), tz_aware=True)
    try:
        await migrate(
            client[args.db],
            apply=args.apply,
            allow_unresolved=args.allow_unresolved,
        )
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(_main())
