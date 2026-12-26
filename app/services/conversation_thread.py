"""Vòng đời cuộc trò chuyện (spec §3.4, luật 8 docs/architech-agent.md).
`thread_id` của checkpointer Orchestrator là `str(thread.id)`.
"""
import asyncio
from datetime import datetime, timedelta
from hashlib import sha256
from weakref import WeakValueDictionary

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.core.clock import to_local
from app.models.conversation_thread import ConversationThread
from app.repositories.conversation_thread import ConversationThreadRepository
from app.services.conversation import CARRY_OVER_MINUTES

_USER_LOCKS: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


class ConversationThreadService:
    def __init__(self, db: AsyncIOMotorDatabase):
        self.repository = ConversationThreadRepository(db)

    async def current(self, user_id: str, now: datetime) -> tuple[ConversationThread, bool]:
        """Cuộc trò chuyện khách đang dùng ở `now`, và cờ vừa mở cuộc mới.

        Dùng tiếp cuộc mới nhất nếu cùng ngày VN với `now`, hoặc lượt cuối của
        nó cách `now` chưa tới `CARRY_OVER_MINUTES` (ca nửa đêm). Ngược lại mở
        cuộc mới, `previous_id` trỏ về cuộc cũ. Luôn đặt `last_turn_at = now`.
        """
        # Adjacent VN dates have different unique auto-open keys. Serialize the
        # lookback so simultaneous requests on either side see each other's thread.
        async with self.lock(user_id):
            thread_id, previous_id, create = await self.select(user_id, now)
            if create:
                return await self.repository.open_automatic(
                    user_id=user_id, day=to_local(now).date(), started_at=now,
                    previous_id=previous_id, thread_id=thread_id)
            await self.repository.touch(thread_id, last_turn_at=now)
            return await self.repository.owned(user_id, thread_id), False

    async def owned(self, user_id: str, thread_id: str) -> ConversationThread | None:
        return await self.repository.owned(user_id, thread_id)

    async def open_automatic(
        self,
        *,
        user_id: str,
        day,
        started_at: datetime,
        previous_id: str | None = None,
        thread_id: str | None = None,
    ) -> tuple[ConversationThread, bool]:
        return await self.repository.open_automatic(
            user_id=user_id, day=day, started_at=started_at, previous_id=previous_id, thread_id=thread_id,
        )

    async def touch(self, thread_id: str, *, last_turn_at: datetime) -> None:
        await self.repository.touch(thread_id, last_turn_at=last_turn_at)

    @staticmethod
    def lock(user_id: str):
        return _USER_LOCKS.setdefault(user_id, asyncio.Lock())

    async def select(self, user_id: str, now: datetime) -> tuple[str, str | None, bool]:
        """Select a reservation target without opening a thread or changing its last admitted activity."""
        previous = await self.repository.most_recent(user_id)
        day = to_local(now).date()
        if previous is not None and (
            previous.day == day or now - previous.last_turn_at < timedelta(minutes=CARRY_OVER_MINUTES)
        ):
            return str(previous.id), None, False
        # Separate denied requests on the same VN day must reserve the same
        # candidate without writing a conversation_threads document.
        candidate = ObjectId(sha256(f"{user_id}:{day.isoformat()}".encode()).digest()[:12])
        return str(candidate), str(previous.id) if previous else None, True
