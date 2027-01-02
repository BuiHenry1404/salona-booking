from collections.abc import Sequence
from typing import Optional

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import ValidationError
from pymongo import ReturnDocument

from app.core.clock import now_utc
from app.core.logging import get_logger
from app.models.service import Service, ServiceCategory
from app.repositories.base import BaseRepository

logger = get_logger(__name__)


class ServiceRepository(BaseRepository[Service]):
    """Kho dịch vụ dùng `_id` (`ObjectId`) làm khoá chính; override
    `create`/`update` để ép validate qua `Service` và chặn ghi nhầm field `id`
    thô vào MongoDB."""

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
        """Nghiêm ngặt: ném nếu một doc khớp không dựng được `Service` — kiểm
        tra trước khi ghi lịch (`get_many`) cần biết ngay khi dữ liệu hỏng,
        không được âm thầm bỏ qua."""
        docs = await self._find_docs_by_ids(ids)
        return {str(doc["_id"]): Service(**doc) for doc in docs}

    async def find_valid_by_ids(self, ids: Sequence[str], *, session=None) -> dict[str, Service]:
        """Như `find_by_ids` nhưng bỏ qua (và log) dòng không dựng được
        `Service` thay vì ném — dùng cho tra cứu chỉ để hiển thị
        (`ServiceCatalogService.lookup_by_ids`), nơi một id hỏng không được
        làm mất tên các id lành khác."""
        docs = await self._find_docs_by_ids(ids, session=session)
        return {str(s.id): s for s in self._rows_to_services(docs)}

    async def _find_docs_by_ids(self, ids: Sequence[str], *, session=None) -> list[dict]:
        valid_oids = [
            ObjectId(i) for i in ids if isinstance(i, str) and ObjectId.is_valid(i)
        ]
        if not valid_oids:
            return []
        cursor = self.collection.find({"_id": {"$in": valid_oids}}, session=session)
        return await cursor.to_list(length=None)

    def _rows_to_services(self, docs: list[dict]) -> list[Service]:
        services = []
        for doc in docs:
            try:
                services.append(Service(**doc))
            except ValidationError as exc:
                logger.warning("service_row_invalid", doc_id=str(doc.get("_id")), error=str(exc))
        return services

    async def find_by_name(self, name: str) -> Optional[Service]:
        return await self.find_one({"name": name})

    async def find_active(
        self, category: Optional[ServiceCategory] = None
    ) -> list[Service]:
        query: dict = {"active": True}
        if category is not None:
            query["category"] = category
        cursor = self.collection.find(query).sort([("category", 1), ("name", 1)])
        docs = await cursor.to_list(length=None)
        return [Service(**doc) for doc in docs]

    async def find_all(self) -> list[Service]:
        """Gồm cả dịch vụ đã ngừng (`active=False`) — nạp bản nhớ Redis.

        Một dòng không dựng được `Service` (dữ liệu hỏng) bị bỏ qua và chỉ
        log, không ném — thông báo cho chủ tiệm cũng đi qua đây nên một dòng
        hỏng không được làm mất tên mọi dịch vụ khác."""
        cursor = self.collection.find({}).sort([("category", 1), ("name", 1)])
        docs = await cursor.to_list(length=None)
        return self._rows_to_services(docs)

    async def upsert_many(
        self, services: Sequence[Service], *, overwrite: bool = False
    ) -> dict[str, str]:
        """Upsert danh mục theo `(category, name)`; mặc định `overwrite=False`
        chỉ chèn mới để không ghi đè chỉnh sửa của Admin hay bật lại dịch vụ
        đã ngừng (`active=False`)."""
        now = now_utc()
        result: dict[str, str] = {}
        for service in services:
            mutable = {
                "aliases": list(service.aliases),
                "price_min": service.price_min,
                "price_max": service.price_max,
                "duration_minutes": service.duration_minutes,
                "active": service.active,
            }
            filt = {"category": service.category, "name": service.name}
            oid = service.id or ObjectId()
            if overwrite:
                update_doc: dict = {
                    "$set": {**mutable, "updated_at": now},
                    "$setOnInsert": {
                        "_id": oid,
                        "category": service.category,
                        "name": service.name,
                        "created_at": now,
                    },
                }
            else:
                update_doc = {
                    "$setOnInsert": {
                        "_id": oid,
                        "category": service.category,
                        "name": service.name,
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
            result[doc["name"]] = str(doc["_id"])
        return result
