from datetime import date, datetime, timedelta, timezone

import pytest
import structlog.testing
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.monitoring import CommandListener

from app.models.conversation import ChatMessage
from app.services.conversation import (
    MAX_MESSAGES_PER_DAY,
    ConversationService,
    day_append_pipeline,
)
from tests.conftest import TEST_DB_NAME, TEST_MONGO_URI

pytestmark = pytest.mark.asyncio

T = datetime(2026, 12, 28, 7, 0, tzinfo=timezone.utc)

# 23:59:50 / 00:00:05 giờ Việt Nam (UTC+7): nửa đêm VN là 17:00 UTC.
JUST_BEFORE_MIDNIGHT_VN = datetime(2026, 12, 28, 16, 59, 50, tzinfo=timezone.utc)
JUST_AFTER_MIDNIGHT_VN = datetime(2026, 12, 28, 17, 0, 5, tzinfo=timezone.utc)


def msg(role, content, at, source="llm"):
    return ChatMessage(role=role, content=content, created_at=at, source=source)


async def _seed_day(test_db, user_id, day, count):
    """Dựng sẵn `count` tin trong document ngày bằng `day_append_pipeline(...,
    cap=None)` — không chèn tay vì lệch cách tính `preview`/`message_count`."""
    entries = [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"tin cũ số {i}",
            "created_at": T + timedelta(seconds=i),
            "source": "llm",
        }
        for i in range(count)
    ]
    touched = T + timedelta(seconds=count - 1 if count else 0)
    pipeline = day_append_pipeline(entries, created_at=touched, updated_at=touched, cap=None)
    await test_db.conversation_days.update_one(
        {"user_id": user_id, "day": day}, pipeline, upsert=True
    )


async def test_first_turn_of_a_day_upserts_inside_a_transaction(test_db):
    svc = ConversationService(test_db)
    async with await test_db.client.start_session() as s:
        async with s.start_transaction():
            await svc.append_turn("u1", [msg("user", "chào", T), msg("assistant", "dạ", T)], session=s)
    doc = await test_db.conversation_days.find_one({}, {"_id": 0})
    assert (doc["user_id"], doc["day"], doc["message_count"], doc["preview"]) == ("u1", "2026-12-28", 2, "chào")
    assert [m["role"] for m in doc["messages"]] == ["user", "assistant"]
    assert set(doc["messages"][0]) == {"role", "content", "created_at", "source"}


async def test_a_turn_spanning_midnight_writes_two_day_documents(test_db):
    svc = ConversationService(test_db)
    async with await test_db.client.start_session() as s:
        async with s.start_transaction():
            await svc.append_turn(
                "u1",
                [
                    msg("user", "hỏi lúc nửa đêm", JUST_BEFORE_MIDNIGHT_VN),
                    msg("assistant", "đáp lúc nửa đêm", JUST_AFTER_MIDNIGHT_VN),
                ],
                session=s,
            )
    docs = {d["day"]: d async for d in test_db.conversation_days.find({}, {"_id": 0})}
    assert set(docs) == {"2026-12-28", "2026-12-29"}
    assert docs["2026-12-28"]["preview"] == "hỏi lúc nửa đêm"
    # Ngày sau không có tin khách: preview lấy tin đầu tiên (của AI).
    assert docs["2026-12-29"]["preview"] == "đáp lúc nửa đêm"


async def test_aborting_a_midnight_turn_leaves_no_day_documents(test_db):
    svc = ConversationService(test_db)
    with pytest.raises(RuntimeError):
        async with await test_db.client.start_session() as s:
            async with s.start_transaction():
                await svc.append_turn(
                    "u1",
                    [
                        msg("user", "hỏi lúc nửa đêm", JUST_BEFORE_MIDNIGHT_VN),
                        msg("assistant", "đáp lúc nửa đêm", JUST_AFTER_MIDNIGHT_VN),
                    ],
                    session=s,
                )
                raise RuntimeError("giả lập lỗi giữa lượt")
    assert await test_db.conversation_days.count_documents({}) == 0


async def test_a_late_arriving_turn_with_an_earlier_time_is_inserted_before(test_db):
    svc = ConversationService(test_db)
    await svc.append_turn("u1", [msg("user", "câu đến sau nhưng muộn hơn", T + timedelta(hours=1))])
    await svc.append_turn("u1", [msg("user", "câu đến sau nhưng sớm hơn", T)])

    doc = await test_db.conversation_days.find_one({}, {"_id": 0})
    assert [m["content"] for m in doc["messages"]] == [
        "câu đến sau nhưng sớm hơn", "câu đến sau nhưng muộn hơn",
    ]
    assert doc["preview"] == "câu đến sau nhưng sớm hơn"


async def test_new_day_documents_created_at_is_the_first_messages_time(test_db):
    """`created_at` chỉ đặt một lần lúc document ngày sinh ra, và phải là mốc
    SỚM NHẤT trong lượt — `updated_at` mới là mốc trễ nhất."""
    svc = ConversationService(test_db)
    await svc.append_turn("u1", [
        msg("assistant", "mở đầu", T),
        msg("user", "câu sau một phút", T + timedelta(minutes=1)),
    ])
    doc = await test_db.conversation_days.find_one({}, {"_id": 0})
    assert doc["created_at"] == T
    assert doc["updated_at"] == T + timedelta(minutes=1)


async def test_an_earlier_turn_that_arrives_late_moves_created_at_back(test_db):
    svc = ConversationService(test_db)
    await svc.append_turn("u1", [msg("user", "đến trước", T)])
    await svc.append_turn("u1", [msg("user", "đến sau, giờ sớm hơn", T - timedelta(minutes=5))])
    doc = await test_db.conversation_days.find_one({}, {"_id": 0})
    assert (doc["created_at"], doc["updated_at"]) == (T - timedelta(minutes=5), T)


async def test_customer_comes_first_when_both_messages_share_a_timestamp(test_db):
    svc = ConversationService(test_db)
    await svc.append_turn("u1", [msg("assistant", "dạ", T), msg("user", "chào", T)])
    assert [m.role for m in await svc.messages_on("u1", date(2026, 12, 28))] == ["user", "assistant"]


async def test_messages_on_returns_only_the_requested_day(test_db):
    svc = ConversationService(test_db)
    await svc.append_turn("u1", [msg("user", "chuyện hôm kia", T)])
    await svc.append_turn("u1", [msg("user", "chuyện hôm nay", T + timedelta(days=1))])

    day1, day2 = T.date(), (T + timedelta(days=1)).date()
    assert [m.content for m in await svc.messages_on("u1", day1)] == ["chuyện hôm kia"]
    assert [m.content for m in await svc.messages_on("u1", day2)] == ["chuyện hôm nay"]
    assert await svc.messages_on("u1", day2 + timedelta(days=5)) == []


async def test_preview_is_the_customers_first_line_even_if_the_assistant_opened_the_day(test_db):
    svc = ConversationService(test_db)
    await svc.append_turn("u1", [msg("assistant", "Dạ con nghe đây ạ", T)])
    await svc.append_turn("u1", [msg("user", "mai 3 giờ chiều được không", T + timedelta(minutes=1))])

    [today] = await svc.list_days("u1")
    assert today.preview == "mai 3 giờ chiều được không"


async def test_messages_on_a_day_is_not_trimmed(test_db):
    """Màn lịch sử là để đọc lại, không phải để nhồi vào prompt — không cắt."""
    await _seed_day(test_db, "u1", "2026-12-28", 80)
    svc = ConversationService(test_db)
    assert len(await svc.messages_on("u1", T.date())) == 80


async def test_source_code_survives_append_turn_and_messages_on(test_db):
    svc = ConversationService(test_db)
    await svc.append_turn("u1", [msg("assistant", "câu mẫu khi lỗi", T, source="code")])

    [message] = await svc.messages_on("u1", T.date())
    assert message.source == "code"


async def test_customer_text_starting_with_dollar_sign_is_stored_verbatim(test_db):
    svc = ConversationService(test_db)
    await svc.append_turn("u1", [msg("user", "$messages", T), msg("assistant", "$$ROOT", T + timedelta(seconds=1))])

    messages = await svc.messages_on("u1", T.date())
    assert [m.content for m in messages] == ["$messages", "$$ROOT"]


async def test_preview_is_the_first_80_code_points_not_bytes(test_db):
    svc = ConversationService(test_db)
    content = ("Xin chào quý khách, tiệm nail của chị Lan xin thông báo giờ mở cửa mới ạ 😍🎉 " * 3)[:200]
    await svc.append_turn("u1", [msg("user", content, T)])

    [today] = await svc.list_days("u1")
    assert today.preview == content[:80]


async def test_a_turn_fits_under_the_cap_and_is_saved(test_db):
    await _seed_day(test_db, "u1", "2026-12-28", 1999)
    svc = ConversationService(test_db)
    await svc.append_turn("u1", [
        msg("user", "câu mới", T + timedelta(hours=1)),
        msg("assistant", "trả lời mới", T + timedelta(hours=1, seconds=1)),
    ])

    doc = await test_db.conversation_days.find_one({"user_id": "u1", "day": "2026-12-28"})
    assert doc["message_count"] == 2001
    assert [m["content"] for m in doc["messages"][-2:]] == ["câu mới", "trả lời mới"]


async def test_a_turn_at_the_cap_is_dropped_whole_and_logged_without_customer_words(test_db):
    await _seed_day(test_db, "u1", "2026-12-28", MAX_MESSAGES_PER_DAY)
    before = await test_db.conversation_days.find_one({"user_id": "u1", "day": "2026-12-28"})
    svc = ConversationService(test_db)

    secret = "điều khách vừa nói không được xuất hiện trong log"
    with structlog.testing.capture_logs() as logs:
        await svc.append_turn("u1", [
            msg("user", secret, T + timedelta(hours=1)),
            msg("assistant", "trả lời bị bỏ", T + timedelta(hours=1, seconds=1)),
        ])

    after = await test_db.conversation_days.find_one({"user_id": "u1", "day": "2026-12-28"})
    assert after == before

    full_logs = [e for e in logs if e["event"] == "chat_history_day_full"]
    assert [e["extra"] for e in full_logs] == [{"user_id": "u1", "day": "2026-12-28"}]
    assert secret not in repr(logs)


async def test_list_days_is_newest_first_and_does_not_fetch_messages(test_db):
    svc = ConversationService(test_db)
    await svc.append_turn("u1", [msg("user", "chuyện hôm kia", T)])
    await svc.append_turn("u1", [msg("user", "chuyện hôm nay", T + timedelta(days=1))])

    listener = _ProjectionListener()
    client = AsyncIOMotorClient(TEST_MONGO_URI, tz_aware=True, event_listeners=[listener])
    try:
        days = await ConversationService(client[TEST_DB_NAME]).list_days("u1")
    finally:
        client.close()

    assert [d.day.isoformat() for d in days] == ["2026-12-29", "2026-12-28"]
    assert listener.find_projections == [{"_id": 0, "day": 1, "message_count": 1, "preview": 1}]


async def test_messages_on_a_day_are_isolated_per_user(test_db):
    svc = ConversationService(test_db)
    await svc.append_turn("u1", [msg("user", "của u1", T)])
    assert await svc.messages_on("u2", T.date()) == []


async def test_list_days_is_empty_for_a_customer_with_no_turns(test_db):
    assert await ConversationService(test_db).list_days("u-ghost") == []


class _ProjectionListener(CommandListener):
    def __init__(self):
        self.find_projections = []

    def started(self, event):
        if event.command_name == "find":
            self.find_projections.append(event.command.get("projection") or {})

    def succeeded(self, event):
        pass

    def failed(self, event):
        pass
