from typing import Optional

import structlog
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from pymongo import IndexModel

from app.core.config import settings

logger = structlog.get_logger(__name__)

CONVERSATION_DAYS_MIGRATION_ID = "conversation_days_v1"


class MongoDatabase:
    """Simple MongoDB connection manager."""

    def __init__(self, uri: str, db_name: str):
        self.uri = uri
        self.db_name = db_name
        self.client: Optional[AsyncIOMotorClient] = None
        self.database: Optional[AsyncIOMotorDatabase] = None

    async def connect(self) -> None:
        """Establish MongoDB connection."""
        try:
            # tz_aware=True: BSON chỉ lưu UTC không kèm offset, mặc định Motor
            # trả datetime naive. Lịch đọc lại từ DB mà mất tzinfo thì trình
            # duyệt hiểu là giờ địa phương và hiện lệch 7 tiếng.
            self.client = AsyncIOMotorClient(self.uri, tz_aware=True)
            self.database = self.client[self.db_name]
            logger.info("MongoDB client created", db_name=self.db_name)
        except Exception as e:
            logger.error("Failed to create MongoDB client", error=str(e))
            raise

    async def disconnect(self) -> None:
        """Close MongoDB connection."""
        if self.client is not None:
            self.client.close()
            logger.info("MongoDB connection closed")

    async def ping(self) -> bool:
        """Test MongoDB connection."""
        try:
            if self.client is None:
                return False
            await self.client.admin.command('ping')
            logger.info("MongoDB ping successful", db_name=self.db_name)
            return True
        except Exception as e:
            logger.error("MongoDB ping failed", error=str(e))
            return False

    def get_database(self) -> AsyncIOMotorDatabase:
        """Get MongoDB database instance."""
        if self.database is None:
            raise RuntimeError("Database not connected. Call connect() first.")
        return self.database

    def get_client(self) -> AsyncIOMotorClient:
        """Get MongoDB client instance."""
        if self.client is None:
            raise RuntimeError("Database not connected. Call connect() first.")
        return self.client


# Business records have no TTL. Partial indexes exclude pre-cutover assembly keys
# and prevent two pending proposals for the same authorized conversation.
PROPOSAL_INDEXES = (
    IndexModel([("user_id", 1), ("thread_id", 1), ("status", 1), ("expires_at", 1)]),
    IndexModel([("user_id", 1), ("thread_id", 1), ("recovery.commit_turn_id", 1)],
               unique=True, name="uniq_proposal_commit_turn",
               partialFilterExpression={"recovery.commit_turn_id": {"$type": "string"}}),
    IndexModel("assembly_key", unique=True, name="uniq_proposal_assembly",
               partialFilterExpression={"assembly_key": {"$type": "string"}}),
    IndexModel([("user_id", 1), ("thread_id", 1)], unique=True, name="uniq_pending_proposal_per_thread",
               partialFilterExpression={"status": "pending", "thread_id": {"$type": "string"}}),
    IndexModel([("user_id", 1), ("thread_id", 1), ("created_at", -1), ("_id", -1)],
               name="idx_proposal_thread_retime",
               partialFilterExpression={"retime_revision.expires_at": {"$type": "date"}}),
)


async def ensure_proposal_indexes(db: AsyncIOMotorDatabase) -> None:
    await db.proposals.create_indexes(list(PROPOSAL_INDEXES))


async def ensure_indexes(db: AsyncIOMotorDatabase) -> None:
    """Tạo mọi index. Gọi lúc khởi động app và trong fixture test.

    Index trên slot_keys BẮT BUỘC là partial lọc status="booked".
    Không được dùng sparse: MongoDB đánh index mảng rỗng thành undefined, nên
    lịch bị hủy thứ hai sẽ ném E11000 dup key: { : undefined }.
    """
    await db["users"].create_index("phone", unique=True)

    await db["appointments"].create_index(
        "slot_keys",
        unique=True,
        partialFilterExpression={"status": "booked"},
        name="uniq_active_slot_keys",
    )
    await db["appointments"].create_index("start_at")
    await db["appointments"].create_index([("user_id", 1), ("start_at", 1)])

    await db["conversation_threads"].create_index(
        [("user_id", 1), ("auto_open_day", 1)], unique=True,
        partialFilterExpression={"auto_open_day": {"$type": "date"}}, name="uniq_auto_open_day",
    )
    await db["salon_turns"].create_index(
        "turn_id", unique=True, name="uniq_salon_turn_id",
        partialFilterExpression={"turn_id": {"$type": "string"}},
    )
    await db["salon_turns"].create_index(
        [("user_id", 1), ("client_message_id", 1)], unique=True,
        partialFilterExpression={"implicit_binding": True}, name="uniq_implicit_message",
    )

    # TTL tự dọn token hết hạn; unique để hai token không bao giờ trùng hash.
    await db["refresh_tokens"].create_index("token_hash", unique=True)
    await db["refresh_tokens"].create_index("expires_at", expireAfterSeconds=0)
    await db["refresh_tokens"].create_index("family_id")
    await db["refresh_tokens"].create_index("user_id")

    # Máy quen: một bản ghi mỗi máy, hết hạn thì TTL tự dọn.
    await db["known_devices"].create_index("token_hash", unique=True)
    await db["known_devices"].create_index("user_id")
    await db["known_devices"].create_index("expires_at", expireAfterSeconds=0)

    # Mỗi khách, mỗi ngày Việt Nam đúng một document lịch sử hiển thị.
    await db["conversation_days"].create_index(
        [("user_id", 1), ("day", 1)], unique=True, name="uniq_user_day",
    )

    await ensure_proposal_indexes(db)

    await db["rate_limits"].create_index("expires_at", expireAfterSeconds=0)
    await db["rate_limits"].create_index([("key", 1), ("created_at", 1)])

    # Danh mục dịch vụ: `_id` là khoá chính (`ObjectId`); `active` tách riêng
    # để lọc tra cứu nhanh.
    await db["services"].create_index("active")

    # Cuộc trò chuyện = thread của Orchestrator (spec §3.4): tra cuộc mới nhất
    # của một khách để quyết định dùng tiếp hay mở cuộc mới.
    await db["conversation_threads"].create_index([("user_id", 1), ("started_at", 1)])


async def drop_legacy_service_id_index(db: AsyncIOMotorDatabase) -> bool:
    """Drop legacy `id` and `slug` indexes on `services` if present (migration/reset only)."""
    if "services" not in await db.list_collection_names():
        return False
    indexes = await db["services"].index_information()
    dropped = False
    for name, info in indexes.items():
        if name == "uniq_service_slug" or list(info.get("key", [])) in (
            [("id", 1)],
            [("slug", 1)],
        ):
            await db["services"].drop_index(name)
            dropped = True
    return dropped


async def verify_service_schema_migrated(db: AsyncIOMotorDatabase) -> None:
    """Fail startup if `services` still has the legacy `id` field or `id_1` index."""
    if "services" not in await db.list_collection_names():
        return
    indexes = await db["services"].index_information()
    has_legacy_index = any(
        list(info.get("key", [])) == [("id", 1)] for info in indexes.values()
    )
    has_legacy_doc = (
        await db["services"].find_one({"id": {"$exists": True}}, {"_id": 1})
    ) is not None
    if has_legacy_index or has_legacy_doc:
        raise RuntimeError(
            "Legacy services schema detected; run "
            "scripts/migrate_service_ids.py --db <name> --apply first"
        )


async def verify_conversations_migrated(db: AsyncIOMotorDatabase) -> None:
    """Fail startup if `conversations` holds messages not yet in `conversation_days`."""
    pending: dict = {"messages.0": {"$exists": True}}
    marker = await db["migrations"].find_one(
        {"_id": CONVERSATION_DAYS_MIGRATION_ID, "status": "completed"}
    )
    if marker is not None:
        # Bản app cũ vẫn ghi sau khi chuyển. So giờ bên trong MongoDB nên đúng cả
        # khi client trả datetime naive (pymongo coi naive là UTC khi gửi lại).
        pending["updated_at"] = {"$gte": marker["started_at"]}
    if await db["conversations"].find_one(pending, {"_id": 1}) is not None:
        raise RuntimeError(
            "Chat history not migrated to conversation_days; run "
            f"scripts/migrate_conversation_days.py --db {db.name} --apply first"
        )


async def create_mongodb_connection(uri: str = None, db_name: str = None) -> MongoDatabase:
    """Create and initialize a MongoDB connection."""
    uri = uri or str(settings.mongo_uri)
    db_name = db_name or settings.mongo_db_name

    mongo_db = MongoDatabase(uri, db_name)
    await mongo_db.connect()

    # Test connection
    if not await mongo_db.ping():
        raise RuntimeError("Failed to establish MongoDB connection")

    return mongo_db

