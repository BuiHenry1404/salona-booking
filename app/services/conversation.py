"""Nhật ký chat hiển thị (`conversation_days`, 1 document/khách/ngày Việt Nam)
cho màn lịch sử của khách. Lịch sử model đọc nằm ở thread checkpointer của
Orchestrator, không ở đây — `TurnLedger.complete` chỉ ghi thêm vào nhật ký này
sau mỗi lượt.
"""
from datetime import date, datetime
from typing import List, Sequence

from motor.motor_asyncio import AsyncIOMotorDatabase

from app.core.clock import to_local
from app.core.logging import get_logger
from app.models.conversation import ChatMessage, DaySummary

logger = get_logger(__name__)

DAYS_COLLECTION = "conversation_days"

# Cuộc trò chuyện còn được dùng tiếp qua nửa đêm nếu lượt cuối cách chưa tới
# ngần này phút — xem `ConversationThreadService.current`.
CARRY_OVER_MINUTES = 30

# Trần số tin một document ngày được giữ — vượt mức thì bỏ cả lượt khỏi lịch
# sử hiển thị (câu trả lời vẫn tới khách qua kênh khác).
MAX_MESSAGES_PER_DAY = 2000

# Độ dài dòng xem trước trong màn lịch sử, tính theo KÝ TỰ.
PREVIEW_CHARS = 80


def split_by_day(messages: Sequence[ChatMessage]) -> dict[str, list[ChatMessage]]:
    """Chia các tin của một lượt theo ngày Việt Nam của `created_at` từng tin."""
    buckets: dict[str, list[ChatMessage]] = {}
    for message in messages:
        day = to_local(message.created_at).date().isoformat()
        buckets.setdefault(day, []).append(message)
    return buckets


def day_append_pipeline(
    entries: list[dict], *, created_at: datetime, updated_at: datetime, cap: int | None,
) -> list[dict]:
    """Update pipeline nối `entries` vào `messages` của document ngày, rồi tính
    lại `message_count` và `preview` từ chính `messages` sau khi nối.

    Hai `$set` tách riêng vì biểu thức trong một `$set` đều đọc document TRƯỚC
    khi sửa: số đếm/preview phải ở stage thứ hai để thấy `messages` đã nối.
    """
    current = {"$ifNull": ["$messages", []]}
    merged = {"$sortArray": {
        "input": {"$concatArrays": [current, {"$literal": entries}]},
        # Trùng giờ (`user`/`assistant` cùng `created_at`, như một lượt bắt đầu
        # và trả lời cùng mốc): "assistant" < "user" theo thứ tự chữ, nên
        # `role: -1` (giảm dần) xếp "user" trước — khách nói trước AI đáp.
        "sortBy": {"created_at": 1, "role": -1},
    }}
    # `$min` / `$max` bỏ qua trường chưa có, nên đúng cả khi document vừa sinh ra.
    opened = {"$min": ["$created_at", created_at]}
    touched = {"$max": ["$updated_at", updated_at]}
    if cap is not None:
        full = {"$gte": [{"$size": current}, cap]}
        merged = {"$cond": [full, "$messages", merged]}
        opened = {"$cond": [full, "$created_at", opened]}
        touched = {"$cond": [full, "$updated_at", touched]}
    first_user = {"$first": {"$filter": {
        "input": "$messages", "as": "m", "cond": {"$eq": ["$$m.role", "user"]}}}}
    return [
        {"$set": {"messages": merged, "created_at": opened, "updated_at": touched}},
        {"$set": {"message_count": {"$size": "$messages"},
                  "preview": {"$let": {
                      "vars": {"m": {"$ifNull": [first_user, {"$first": "$messages"}]}},
                      "in": {"$substrCP": ["$$m.content", 0, PREVIEW_CHARS]}}}}},
    ]


class ConversationService:
    def __init__(self, db: AsyncIOMotorDatabase):
        self.collection = db[DAYS_COLLECTION]

    async def append_turn(
        self, user_id: str, messages: Sequence[ChatMessage], *, session=None,
    ) -> None:
        """Ghi các tin của một lượt, chia theo ngày Việt Nam — một upsert dạng
        pipeline cho mỗi ngày chạm tới (thường là một, đôi khi hai nếu lượt vắt
        qua nửa đêm)."""
        for day, day_messages in split_by_day(messages).items():
            entries = [m.model_dump() for m in day_messages]
            times = [m.created_at for m in day_messages]
            pipeline = day_append_pipeline(
                entries, created_at=min(times), updated_at=max(times), cap=MAX_MESSAGES_PER_DAY,
            )
            result = await self.collection.update_one(
                {"user_id": user_id, "day": day}, pipeline, upsert=True, session=session,
            )
            if result.modified_count == 0 and result.upserted_id is None:
                logger.warning("chat_history_day_full", extra={"user_id": user_id, "day": day})

    async def list_days(self, user_id: str) -> List[DaySummary]:
        """Các ngày khách từng nhắn, mới nhất trước. Không tải `messages`."""
        cursor = self.collection.find(
            {"user_id": user_id},
            {"_id": 0, "day": 1, "message_count": 1, "preview": 1},
        ).sort("day", -1)
        return [
            DaySummary(
                day=date.fromisoformat(doc["day"]),
                message_count=doc["message_count"],
                preview=doc["preview"],
            )
            async for doc in cursor
        ]

    async def messages_on(self, user_id: str, day: date) -> List[ChatMessage]:
        """Toàn bộ tin của một ngày, KHÔNG cắt theo ngân sách token.

        Đây là màn đọc lại của khách, không phải thứ nhồi vào prompt — cắt bớt
        ở đây chỉ làm mất chữ khách đã nói.
        """
        doc = await self.collection.find_one({"user_id": user_id, "day": day.isoformat()})
        if doc is None:
            return []
        return [ChatMessage(**m) for m in doc["messages"]]
