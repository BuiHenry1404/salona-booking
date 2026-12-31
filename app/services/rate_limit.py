from datetime import timedelta

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.core.clock import now_utc
from app.core.errors import RateLimitedError


class RateLimitService:
    """Đếm số lần thử trong một cửa sổ thời gian, lưu ở Mongo.

    Không giữ trong bộ nhớ tiến trình: biến RAM mất khi restart và không dùng
    được nếu về sau chạy nhiều tiến trình. Dùng cho đăng nhập và các nơi cần
    giữ đúng từng lần thử; bộ đếm lời gọi AI theo giờ dùng Redis khi có, xem
    `budget.py`.
    """

    def __init__(self, db: AsyncIOMotorDatabase):
        self.db = db
        self.collection = db["rate_limits"]

    async def hit(
        self,
        key: str,
        window_seconds: int = 3600,
        *,
        session=None,
        turn_id: str | None = None,
    ) -> None:
        """Ghi một dấu, không kiểm gì. `session`: dấu thuộc transaction của
        caller — transaction abort thì dấu cũng mất (ghi lịch qua chat, Task 3.6)."""
        now = now_utc()
        doc: dict = {
            "key": key,
            "created_at": now,
            "expires_at": now + timedelta(seconds=window_seconds),
        }
        if turn_id is not None:
            doc["turn_id"] = turn_id
        await self.collection.insert_one(doc, session=session)

    async def _count(self, key: str, window_seconds: int, *, session=None) -> int:
        window_start = now_utc() - timedelta(seconds=window_seconds)
        return await self.collection.count_documents(
            {"key": key, "created_at": {"$gte": window_start}}, session=session
        )

    async def retry_after_seconds(self, key: str, limit: int, window_seconds: int) -> int:
        """Còn bao lâu nữa thì gửi lại được.

        Chuẩn IETF (Retry-After) khuyên nói rõ con số để client tự điều tiết.
        Không có con số thì người dùng bấm hoài — mà `check_and_hit` tính cả
        những lần đã bị từ chối, nên bấm hoài là tự khoá mình lâu thêm.

        Dấu hết hạn theo thứ tự cũ nhất trước. Đang có N dấu trong cửa sổ; lượt
        sau muốn lọt thì trước khi ghi phải còn <= limit-1, tức N-limit+1 dấu cũ
        nhất phải rơi ra. Dấu thứ đó (bỏ qua N-limit dấu đầu) hết hạn lúc
        created_at + window.
        """
        window_start = now_utc() - timedelta(seconds=window_seconds)
        total = await self._count(key, window_seconds)
        skip = max(total - limit, 0)
        docs = await (
            self.collection.find({"key": key, "created_at": {"$gte": window_start}})
            .sort("created_at", 1)
            .skip(skip)
            .limit(1)
            .to_list(length=1)
        )
        if not docs:
            return 0
        remaining = docs[0]["created_at"] + timedelta(seconds=window_seconds) - now_utc()
        return max(int(remaining.total_seconds()) + 1, 1)

    async def check(self, key: str, limit: int, window_seconds: int, *, session=None) -> None:
        """Kiểm mà KHÔNG ghi dấu — dùng cho trần gọi LLM (`budget.py`).

        Có khoảng hở giữa lúc kiểm và lúc ghi, nên nhiều request song song có
        thể cùng lọt. Chỗ nào không chấp nhận được thì dùng `reserve`.
        """
        if await self._count(key, window_seconds, session=session) >= limit:
            raise RateLimitedError()

    async def reserve(self, key: str, limit: int, window_seconds: int) -> ObjectId:
        """Giữ một chỗ trong hạn mức, trả về id của dấu để `release` về sau.

        Ghi trước rồi mới đếm, cùng lý do với `check_and_hit`. Khác ở chỗ bị
        chặn thì xoá dấu vừa ghi, nên bấm hoài lúc đang khoá không làm khoá lâu
        thêm. Các request song song sát trần có thể cùng bị chặn: chấp nhận.
        """
        now = now_utc()
        result = await self.collection.insert_one({
            "key": key,
            "created_at": now,
            "expires_at": now + timedelta(seconds=window_seconds),
        })
        mark_id = result.inserted_id
        if await self._count(key, window_seconds) > limit:
            await self.release(mark_id)
            raise RateLimitedError()
        return mark_id

    async def release(self, mark_id: ObjectId) -> None:
        """Trả lại đúng dấu đã giữ, không đụng dấu khác cùng khoá."""
        await self.collection.delete_one({"_id": mark_id})

    async def check_and_hit(self, key: str, limit: int = 5, window_seconds: int = 3600,
                            *, session=None, turn_id: str | None = None) -> None:
        """Ghi TRƯỚC rồi mới đếm — thứ tự này là cố ý.

        Đếm trước rồi ghi thì giữa hai thao tác có một await, và mọi request
        đang chờ đều đọc được cùng một con số cũ: 20 request đồng thời cùng
        thấy count=0, cùng kết luận chưa chạm ngưỡng, rồi mới lần lượt ghi —
        cả 20 đều lọt. Uvicorn chạy 1 worker nhưng là async, nên đúng đủ điều
        kiện xảy ra. Đảo lại thì mỗi request đã ghi dấu của mình trước khi đếm,
        nên burst tự đếm cả chính nó và bị chặn.

        Đánh đổi đã cân nhắc: cửa sổ tính cả những lần đã bị từ chối, và một
        burst sẽ khoá luôn người dùng thật đến hết cửa sổ. Với chức năng đổi
        mật khẩu thì chặn nhầm an toàn hơn cho lọt.
        """
        if turn_id is not None:
            # The durable admission survives both process restarts and expiry of the quota window.
            async def admit(tx):
                admitted = await self.db.salon_turns.update_one(
                    {"turn_id": turn_id, "quota_accepted": {"$ne": True}},
                    {"$set": {"quota_accepted": True}}, session=tx)
                if not admitted.matched_count:
                    return
                # Contending admissions must conflict even when they insert different hit documents.
                await self.collection.update_one(
                    {"_id": "admit:" + key},
                    {"$inc": {"version": 1}, "$set": {"expires_at": now_utc() + timedelta(seconds=window_seconds)}},
                    upsert=True, session=tx,
                )
                await self.check(key, limit, window_seconds, session=tx)
                await self.hit(key, window_seconds, session=tx, turn_id=turn_id)

            async with await self.db.client.start_session() as tx:
                await tx.with_transaction(admit)
            return
        await self.hit(key, window_seconds, session=session)
        if await self._count(key, window_seconds, session=session) > limit:
            raise RateLimitedError()

    async def refund(self, key: str, *, turn_id: str) -> bool:
        """Undo a turn-scoped quota admission (e.g. server Composer Lock refusal)."""
        refunded = False

        async def _undo(tx):
            nonlocal refunded
            refunded = False
            res = await self.collection.delete_one({"key": key, "turn_id": turn_id}, session=tx)
            refunded = res.deleted_count > 0
            if refunded:
                await self.db.salon_turns.update_one(
                    {"turn_id": turn_id},
                    {"$unset": {"quota_accepted": ""}},
                    session=tx,
                )

        async with await self.db.client.start_session() as tx:
            await tx.with_transaction(_undo)
        return refunded


def too_fast_message(retry_after_seconds: int) -> str:
    minutes = max(round(retry_after_seconds / 60), 1)
    when = "1 tiếng" if minutes >= 60 else f"{minutes} phút"
    return (f"Anh chị nhắn hơi nhanh, khoảng {when} nữa nhắn lại giúp em nhé. "
            "Gấp thì anh chị gọi thẳng cho tiệm ạ.")
