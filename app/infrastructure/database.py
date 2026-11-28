from typing import Optional
import structlog
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from app.core.config import settings

logger = structlog.get_logger(__name__)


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

    # Mỗi khách đúng một document hội thoại.
    await db["conversations"].create_index("user_id", unique=True)

    # Đề xuất chờ khách đồng ý (ProposalService). KHÔNG có TTL: đề xuất đã
    # duyệt/từ chối là dấu vết vì sao một lịch được ghi; hết hạn tính bằng
    # `expires_at` lúc đọc, không phải bằng việc xoá document.
    proposals = db["proposals"]
    await proposals.create_index([("user_id", 1), ("thread_id", 1), ("status", 1), ("expires_at", 1)])
    await proposals.create_index(
        [("user_id", 1), ("thread_id", 1), ("recovery.commit_turn_id", 1)],
        unique=True, name="uniq_proposal_commit_turn", partialFilterExpression={"recovery.commit_turn_id": {"$type": "string"}},
    )
    await proposals.create_index(
        "assembly_key", unique=True, name="uniq_proposal_assembly",
        partialFilterExpression={"assembly_key": {"$type": "string"}},
    )
    await proposals.create_index(
        [("user_id", 1), ("thread_id", 1)], unique=True, name="uniq_pending_proposal_per_thread",
        partialFilterExpression={"status": "pending", "thread_id": {"$type": "string"}},
    )

    await db["rate_limits"].create_index("expires_at", expireAfterSeconds=0)
    await db["rate_limits"].create_index([("key", 1), ("created_at", 1)])

    # Dedupe tin nhắn (Task 10, fallback Mongo khi không có Redis). Unique theo
    # cặp để một message_id lặp lại của CÙNG khách mới bị chặn — khách khác
    # dùng trùng uuid (không nên xảy ra, nhưng không loại trừ) không đụng nhau.
    # TTL 24h dọn rác, không phải cơ chế chống trùng (đó là unique index).
    await db["message_inbox"].create_index(
        [("user_id", 1), ("message_id", 1)], unique=True
    )
    await db["message_inbox"].create_index("expires_at", expireAfterSeconds=0)

    # Danh mục dịch vụ: `id` là khoá nghiệp vụ dùng để upsert và tra cứu
    # (không phải `_id` của Mongo); `active` tách riêng để lọc tra cứu nhanh.
    await db["services"].create_index("id", unique=True)
    await db["services"].create_index("active")

    # Phiên chờ của agent con (spec §5): mỗi khách tối đa một phiên cho mỗi
    # agent — mở phiên mới cùng agent ghi đè phiên cũ (upsert theo khoá này).
    await db["waiting_sessions"].create_index([("user_id", 1), ("agent", 1)], unique=True)

    # Cuộc trò chuyện = thread của Orchestrator (spec §3.4): tra cuộc mới nhất
    # của một khách để quyết định dùng tiếp hay mở cuộc mới.
    await db["conversation_threads"].create_index([("user_id", 1), ("started_at", 1)])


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

