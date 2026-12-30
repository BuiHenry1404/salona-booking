"""Copy legacy `conversations` (one document per customer) into `conversation_days`.

Merge-only and idempotent: existing daily messages are never replaced or removed,
and `conversations` is left untouched. Stop the app and take a backup before --apply.
"""

import argparse
import asyncio
from collections import Counter
from datetime import datetime
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from pydantic import ValidationError

from app.core.clock import now_ms
from app.core.config import settings
from app.infrastructure.database import CONVERSATION_DAYS_MIGRATION_ID, ensure_indexes
from app.models.conversation import ChatMessage
from app.services.conversation import DAYS_COLLECTION, day_append_pipeline, split_by_day


def _key(message: ChatMessage) -> tuple:
    return (message.created_at, message.role, message.content, message.source)


def _read_legacy(doc: dict[str, Any]) -> tuple[str, list[ChatMessage]]:
    """Errors name the document only: its messages are private customer text."""
    user_id = doc.get("user_id")
    if not isinstance(user_id, str) or not user_id:
        raise ValueError(f"conversations _id={doc['_id']} has no valid user_id")
    messages = []
    for index, raw in enumerate(doc.get("messages") or []):
        where = f"conversations _id={doc['_id']} message #{index}"
        # Check the raw value: ChatMessage would silently fill in the current time.
        if not isinstance(raw, dict) or not isinstance(raw.get("created_at"), datetime):
            raise ValueError(f"{where} has no valid created_at")
        try:
            messages.append(ChatMessage(**raw))
        except ValidationError as exc:
            fields = sorted({str(error["loc"][0]) for error in exc.errors()})
            raise ValueError(f"{where} has invalid {', '.join(fields)}") from None
    return user_id, messages


async def _missing(
    db: AsyncIOMotorDatabase, user_id: str, day: str, old: list[ChatMessage],
) -> list[ChatMessage]:
    """Old messages not yet in the daily document, counting identical ones separately."""
    doc = await db[DAYS_COLLECTION].find_one({"user_id": user_id, "day": day}, {"messages": 1})
    present = Counter(_key(ChatMessage(**m)) for m in (doc or {}).get("messages", []))
    missing = []
    for message in old:
        key = _key(message)
        if present[key] > 0:
            present[key] -= 1
        else:
            missing.append(message)
    return missing


async def migrate(db: AsyncIOMotorDatabase, *, apply: bool) -> dict[str, int]:
    # Taken before reading: the startup guard compares later legacy writes with it.
    started_at = now_ms()

    async for doc in db["conversations"].find({}):
        _read_legacy(doc)

    if apply:
        await ensure_indexes(db)

    result = {"users": 0, "days": 0, "messages": 0, "added": 0}
    async for doc in db["conversations"].find({}).sort("_id", 1):
        user_id, messages = _read_legacy(doc)
        if not messages:
            continue
        days = split_by_day(messages)
        result["users"] += 1
        result["days"] += len(days)
        result["messages"] += len(messages)
        for day, old in days.items():
            missing = await _missing(db, user_id, day, old)
            result["added"] += len(missing)
            if not apply or not missing:
                continue
            times = [m.created_at for m in missing]
            await db[DAYS_COLLECTION].update_one(
                {"user_id": user_id, "day": day},
                day_append_pipeline(
                    [m.model_dump() for m in missing],
                    created_at=min(times), updated_at=max(times), cap=None,
                ),
                upsert=True,
            )
            if await _missing(db, user_id, day, old):
                raise RuntimeError(
                    f"Messages still missing after copy: user_id={user_id} day={day}"
                )

    if apply:
        await db["migrations"].replace_one(
            {"_id": CONVERSATION_DAYS_MIGRATION_ID},
            {"status": "completed", "started_at": started_at, "completed_at": now_ms()},
            upsert=True,
        )

    mode = "apply" if apply else "dry-run"
    print(f"{db.name} {mode}", *(f"{k}={v}" for k, v in result.items()))
    return result


async def _main() -> None:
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
