from collections.abc import Sequence
from typing import Optional

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ReturnDocument

from app.core.clock import now_utc
from app.models.service import Service, ServiceCategory
from app.repositories.base import BaseRepository


class ServiceRepository(BaseRepository[Service]):
    """Kho dịch vụ dùng `_id` (`ObjectId`) làm khoá chính và `slug` tuỳ chọn
    với partial unique index; override `create`/`update` để ép validate qua
    `Service` và chặn ghi nhầm field `id` thô vào MongoDB."""

    def __init__(self, db: AsyncIOMotorDatabase):
        super().__init__(db, Service, "services")

    async def create(self, data: dict, *, session=None) -> Service:
        cleaned = dict(data)
        raw_id = cleaned.pop("id", None)
        if raw_id is not None and "_id" not in cleaned:
            cleaned["_id"] = raw_id
        if cleaned.get("_id") is None:
            cleaned.pop("_id", None)
        svc = Service(**cleaned)
        now = now_utc()
        doc = svc.model_dump(by_alias=True)
        if doc.get("_id") is None:
            doc["_id"] = ObjectId()
        doc["created_at"] = now
        doc["updated_at"] = now
        await self.collection.insert_one(doc, session=session)
        return Service(**doc)

    async def update(self, doc_id: str, update_data: dict) -> Optional[Service]:
        if not ObjectId.is_valid(doc_id):
            return None
        cleaned = dict(update_data)
        cleaned.pop("id", None)
        cleaned.pop("_id", None)
        if "slug" in cleaned and isinstance(cleaned["slug"], str):
            cleaned["slug"] = cleaned["slug"].strip() or None
        existing = await self.collection.find_one({"_id": ObjectId(doc_id)})
        if existing is None:
            return None
        merged = {**existing, **cleaned}
        Service(**merged)
        return await super().update(doc_id, cleaned)

    async def find_by_service_id(self, service_id: str) -> Optional[Service]:
        """Đọc kể cả dịch vụ đã `active=False` — lịch cũ còn cần đọc tên."""
        return await self.get_by_id(service_id)

    async def find_by_ids(self, ids: Sequence[str]) -> dict[str, Service]:
        valid_oids = [
            ObjectId(i) for i in ids if isinstance(i, str) and ObjectId.is_valid(i)
        ]
        if not valid_oids:
            return {}
        cursor = self.collection.find({"_id": {"$in": valid_oids}})
        docs = await cursor.to_list(length=None)
        return {str(doc["_id"]): Service(**doc) for doc in docs}

    async def find_by_slug(self, slug: str) -> Optional[Service]:
        return await self.find_one({"slug": slug})

    async def find_active(
        self, category: Optional[ServiceCategory] = None
    ) -> list[Service]:
        query: dict = {"active": True}
        if category is not None:
            query["category"] = category
        cursor = self.collection.find(query).sort([("category", 1), ("name", 1)])
        docs = await cursor.to_list(length=None)
        return [Service(**doc) for doc in docs]

    async def upsert_many(
        self, services: Sequence[Service], *, overwrite: bool = False
    ) -> dict[str, str]:
        """Upsert danh mục; mặc định `overwrite=False` chỉ chèn mới để không
        ghi đè chỉnh sửa của Admin hay bật lại dịch vụ đã ngừng (`active=False`)."""
        now = now_utc()
        result: dict[str, str] = {}
        for service in services:
            mutable = {
                "category": service.category,
                "name": service.name,
                "aliases": list(service.aliases),
                "price_min": service.price_min,
                "price_max": service.price_max,
                "duration_minutes": service.duration_minutes,
                "active": service.active,
            }
            oid = service.id or ObjectId()
            if service.slug is not None:
                filt: dict = {"slug": service.slug}
                if overwrite:
                    update_doc: dict = {
                        "$set": {**mutable, "updated_at": now},
                        "$setOnInsert": {
                            "_id": oid,
                            "slug": service.slug,
                            "created_at": now,
                        },
                    }
                else:
                    update_doc = {
                        "$setOnInsert": {
                            "_id": oid,
                            "slug": service.slug,
                            **mutable,
                            "created_at": now,
                            "updated_at": now,
                        }
                    }
            else:
                filt = {"_id": oid}
                if overwrite:
                    update_doc = {
                        "$set": {"slug": None, **mutable, "updated_at": now},
                        "$setOnInsert": {"created_at": now},
                    }
                else:
                    update_doc = {
                        "$setOnInsert": {
                            "slug": None,
                            **mutable,
                            "created_at": now,
                            "updated_at": now,
                        }
                    }
            doc = await self.collection.find_one_and_update(
                filt,
                update_doc,
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
            key = doc.get("slug") or str(doc["_id"])
            result[key] = str(doc["_id"])
        return result
