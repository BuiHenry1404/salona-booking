from datetime import datetime

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ReturnDocument

from app.core.clock import ensure_aware, local_day_bounds, now_utc, to_local
from app.models.proposal import Proposal


def _scope(user_id: str, thread_id: str) -> dict:
    if not isinstance(thread_id, str) or not thread_id.strip():
        raise ValueError("A proposal requires a thread_id")
    return {"user_id": user_id, "thread_id": thread_id}


def _owned(user_id: str, thread_id: str, proposal_id) -> dict:
    # Invalid client IDs match no document.
    oid = ObjectId(proposal_id) if ObjectId.is_valid(proposal_id) else None
    return {**_scope(user_id, thread_id), "_id": oid}


class ProposalRepository:
    """All proposal reads and conditional transitions use the trusted conversation scope."""

    def __init__(self, db: AsyncIOMotorDatabase):
        self.collection = db["proposals"]

    async def insert(self, data: dict, *, user_id: str, thread_id: str, now: datetime, session=None) -> Proposal:
        doc = {**data, **_scope(user_id, thread_id), "created_at": now, "updated_at": now}
        proposal = Proposal(**doc)
        await self.collection.insert_one({**doc, "_id": proposal.id}, session=session)
        return proposal

    async def by_assembly_key(self, user_id: str, key: str, *, thread_id: str) -> Proposal | None:
        doc = await self.collection.find_one({**_scope(user_id, thread_id), "assembly_key": key})
        return Proposal(**doc) if doc else None

    async def expire_pending(self, user_id: str, *, thread_id: str, now: datetime) -> None:
        now = ensure_aware(now)
        await self.collection.update_many(
            {**_scope(user_id, thread_id), "status": "pending", "expires_at": {"$lte": now}},
            {"$set": {"status": "expired", "updated_at": now}},
        )

    async def by_commit_turn(self, user_id: str, *, thread_id: str, turn_id: str) -> Proposal | None:
        doc = await self.collection.find_one({**_scope(user_id, thread_id), "recovery.commit_turn_id": turn_id})
        return Proposal(**doc) if doc else None

    async def outstanding(self, user_id: str, *, thread_id: str) -> Proposal | None:
        doc = await self.collection.find_one(
            {**_scope(user_id, thread_id), "status": {"$in": ["pending", "approving"]}},
            sort=[("created_at", -1), ("_id", -1)],
        )
        return Proposal(**doc) if doc else None

    async def latest_for_user(self, user_id: str, *, thread_id: str) -> Proposal | None:
        doc = await self.collection.find_one(_scope(user_id, thread_id), sort=[("created_at", -1), ("_id", -1)])
        return Proposal(**doc) if doc else None

    async def get_owned(self, user_id: str, proposal_id: str, *, thread_id: str, session=None) -> Proposal | None:
        doc = await self.collection.find_one(_owned(user_id, thread_id, proposal_id), session=session)
        return Proposal(**doc) if doc else None

    async def claim(self, user_id: str, proposal_id: str, *, thread_id: str, now: datetime,
                    turn_at: datetime, session=None) -> Proposal | None:
        doc = await self.collection.find_one_and_update(
            {**_owned(user_id, thread_id, proposal_id), "status": "pending",
             "expires_at": {"$gt": now}, "created_at": {"$lt": turn_at}},
            {"$set": {"status": "approving", "approving_at": now}},
            return_document=ReturnDocument.AFTER, session=session,
        )
        return Proposal(**doc) if doc else None

    async def transition(self, proposal_id, from_status: str, to_status: str, extra: dict | None = None,
                         *, user_id: str, thread_id: str, match: dict | None = None, session=None) -> bool:
        result = await self.collection.update_one(
            {**(match or {}), **_owned(user_id, thread_id, proposal_id), "status": from_status},
            {"$set": {**(extra or {}), "status": to_status, "updated_at": now_utc()}}, session=session,
        )
        return result.modified_count == 1

    async def closed_earlier_today(self, user_id: str, before: datetime, *, thread_id: str) -> list[Proposal]:
        start, _ = local_day_bounds(to_local(before).date())
        cursor = self.collection.find({
            **_scope(user_id, thread_id), "status": {"$in": ["rejected", "superseded", "expired"]},
            "created_at": {"$gte": start, "$lt": before},
        })
        return [Proposal(**doc) async for doc in cursor]

    async def append_next_request(
        self,
        user_id: str,
        proposal_id: str,
        queued_request: dict,
        *,
        thread_id: str,
        commit_turn_id: str,
    ) -> Proposal | None:
        """Atomically push a queued request onto Card #1 once per intent_id."""
        intent_id = queued_request.get("intent_id")
        if not intent_id:
            return None
        now = now_utc()
        doc = await self.collection.find_one_and_update(
            {
                **_owned(user_id, thread_id, proposal_id),
                "status": "pending",
                "expires_at": {"$gt": now},
                "recovery.commit_turn_id": commit_turn_id,
                "recovery.request.next_requests.intent_id": {"$ne": intent_id},
            },
            {
                "$push": {"recovery.request.next_requests": queued_request},
                "$set": {"updated_at": now},
            },
            return_document=ReturnDocument.AFTER,
        )
        return Proposal(**doc) if doc else None

    async def unreported_expired_with_queue(
        self,
        user_id: str,
        *,
        thread_id: str,
    ) -> list[Proposal]:
        """Expired proposals whose queued follow-up requests have not yet been reported dropped."""
        docs = await self.collection.find(
            {
                **_scope(user_id, thread_id),
                "status": "expired",
                "recovery.dropped_reported": {"$ne": True},
                "recovery.request.next_requests.0": {"$exists": True},
            },
            sort=[("created_at", 1), ("_id", 1)],
        ).to_list(length=20)
        return [Proposal(**d) for d in docs]

    async def mark_dropped_reported(
        self,
        user_id: str,
        proposal_id: str,
        *,
        thread_id: str,
    ) -> bool:
        """Mark an expired queued proposal's dropped follow-up requests as reported."""
        res = await self.collection.update_one(
            {**_owned(user_id, thread_id, proposal_id), "recovery.dropped_reported": {"$ne": True}},
            {"$set": {"recovery.dropped_reported": True, "updated_at": now_utc()}},
        )
        return res.modified_count == 1

    async def consume_active_retime(
        self,
        user_id: str,
        *,
        thread_id: str,
        now: datetime,
        cutoff: datetime,
        turn_id: str | None = None,
        exclude_id=None,
        session=None,
    ) -> int:
        """Consume unexpired active re-time revisions in this thread when a new proposal is created."""
        now_dt = ensure_aware(now)
        cutoff_dt = ensure_aware(cutoff)
        query: dict = {
            **_scope(user_id, thread_id),
            "retime_revision": {"$type": "object"},
            "retime_revision.consumed_at": None,
            "retime_revision.expires_at": {"$gt": cutoff_dt},
        }
        if exclude_id is not None:
            query["_id"] = {"$ne": exclude_id}
        res = await self.collection.update_many(
            query,
            {
                "$set": {
                    "retime_revision.consumed_at": now_dt,
                    "retime_revision.consumed_by_turn_id": turn_id,
                    "updated_at": now_dt,
                }
            },
            session=session,
        )
        return res.modified_count

    async def active_retime_revision(
        self,
        user_id: str,
        *,
        thread_id: str,
        now: datetime,
        turn_id: str | None = None,
    ) -> Proposal | None:
        """Find the latest active unexpired re-time revision (or the one consumed by `turn_id`)."""
        now_dt = ensure_aware(now)
        query: dict = {
            **_scope(user_id, thread_id),
            "status": {"$in": ["superseded", "failed"]},
            "retime_revision": {"$type": "object"},
            "retime_revision.expires_at": {"$gt": now_dt},
        }
        if turn_id is None:
            query["retime_revision.consumed_at"] = None
        else:
            query["$or"] = [
                {"retime_revision.consumed_at": None},
                {"retime_revision.consumed_by_turn_id": turn_id},
            ]
        doc = await self.collection.find_one(query, sort=[("created_at", -1), ("_id", -1)])
        return Proposal(**doc) if doc else None

    async def unreported_expired_retimes(
        self,
        user_id: str,
        *,
        thread_id: str,
        now: datetime,
    ) -> list[Proposal]:
        """Unconsumed re-time revisions that have expired and have not yet been reported dropped."""
        now_dt = ensure_aware(now)
        docs = await self.collection.find(
            {
                **_scope(user_id, thread_id),
                "status": {"$in": ["superseded", "failed"]},
                "retime_revision": {"$type": "object"},
                "retime_revision.consumed_at": None,
                "retime_revision.expires_at": {"$lte": now_dt},
                "retime_revision.dropped_reported": {"$ne": True},
            },
            sort=[("created_at", 1), ("_id", 1)],
        ).to_list(length=20)
        return [Proposal(**d) for d in docs]

    async def mark_retime_dropped_reported(
        self,
        user_id: str,
        proposal_id: str,
        *,
        thread_id: str,
    ) -> bool:
        """Mark an expired re-time revision's drop notice as reported."""
        res = await self.collection.update_one(
            {
                **_owned(user_id, thread_id, proposal_id),
                "retime_revision": {"$type": "object"},
                "retime_revision.dropped_reported": {"$ne": True},
            },
            {"$set": {"retime_revision.dropped_reported": True, "updated_at": now_utc()}},
        )
        return res.modified_count == 1
