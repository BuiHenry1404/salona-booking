from datetime import datetime
from typing import Optional

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ReturnDocument

from app.core.clock import now_utc
from app.models.known_device import KnownDevice
from app.repositories.base import BaseRepository

# Sai mã khôi phục chừng này lần thì máy không còn là máy quen.
DEVICE_MAX_ATTEMPTS = 5


class KnownDeviceRepository(BaseRepository[KnownDevice]):
    def __init__(self, db: AsyncIOMotorDatabase):
        super().__init__(db, KnownDevice, "known_devices")

    async def create_device(
        self, user_id: str, token_hash: str, expires_at: datetime
    ) -> KnownDevice:
        return await self.create({
            "user_id": user_id,
            "token_hash": token_hash,
            "attempts": 0,
            "last_used_at": now_utc(),
            "expires_at": expires_at,
        })

    async def find_valid(self, user_id: str, token_hash: str) -> Optional[KnownDevice]:
        """Lọc `expires_at` ngay trong truy vấn: bộ dọn TTL của Mongo trễ
        khoảng 60 giây, bản ghi hết hạn vẫn còn nằm đó."""
        return await self.find_one({
            "user_id": user_id,
            "token_hash": token_hash,
            "expires_at": {"$gt": now_utc()},
            "attempts": {"$lt": DEVICE_MAX_ATTEMPTS},
        })

    async def claim_attempt(self, token_hash: str) -> Optional[KnownDevice]:
        """Trừ một lượt thử mã khôi phục, trả bản ghi SAU khi tăng.

        `None` = hết lượt hoặc bản ghi vừa bị xoá. Lọc và tăng trong cùng một
        lệnh để các request song song không cùng lọt.
        """
        doc = await self.collection.find_one_and_update(
            {"token_hash": token_hash, "attempts": {"$lt": DEVICE_MAX_ATTEMPTS}},
            {"$inc": {"attempts": 1}},
            return_document=ReturnDocument.AFTER,
        )
        return KnownDevice(**doc) if doc else None

    async def touch(self, device_id: str, expires_at: datetime) -> bool:
        """Đặt lại lượt thử và hạn dùng sau một lần đăng nhập hoặc nhập mã đúng.
        `False` = bản ghi vừa bị xoá."""
        now = now_utc()
        result = await self.collection.update_one(
            {"_id": ObjectId(device_id)},
            {"$set": {
                "attempts": 0, "last_used_at": now, "expires_at": expires_at, "updated_at": now,
            }},
        )
        return result.matched_count == 1

    async def trim(self, user_id: str, keep: int) -> None:
        """Giữ `keep` máy dùng gần đây nhất. Không xét ngày tạo, kẻo xoá đúng
        chiếc máy dùng hằng ngày."""
        cursor = self.collection.find({"user_id": user_id}, {"_id": 1})
        cursor = cursor.sort([("last_used_at", -1), ("_id", -1)]).skip(keep)
        extra_ids = [doc["_id"] async for doc in cursor]
        if extra_ids:
            await self.delete_many({"_id": {"$in": extra_ids}})

    async def delete_for_user(self, user_id: str, keep_token_hash: Optional[str] = None) -> None:
        query: dict = {"user_id": user_id}
        if keep_token_hash is not None:
            query["token_hash"] = {"$ne": keep_token_hash}
        await self.delete_many(query)
