"""Tests for scripts/migrate_conversation_days.py and the startup guard."""

import asyncio
import time
import traceback
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import MongoClient
from pymongo.errors import OperationFailure

import main
from app.core.clock import now_utc
from app.infrastructure import database
from app.infrastructure.database import (
    CONVERSATION_DAYS_MIGRATION_ID,
    verify_conversations_migrated,
)
from app.models.conversation import ChatMessage
from app.services.conversation import ConversationService
from scripts import migrate_conversation_days as script
from scripts.migrate_conversation_days import migrate
from tests.conftest import TEST_DB_NAME, TEST_MONGO_URI

# 10:00 giờ Việt Nam ngày 2026-12-20.
DAY1 = datetime(2026, 12, 20, 3, 0, tzinfo=timezone.utc)
DAY2 = DAY1 + timedelta(days=1)
SECRET = "chữ-riêng-của-khách"


def _msg(role: str, content: str, at: datetime, **extra) -> dict:
    return {"role": role, "content": content, "created_at": at, "source": "llm", **extra}


async def _legacy(db, user_id: str, messages: list[dict], **extra) -> ObjectId:
    doc = {
        "_id": ObjectId(), "user_id": user_id, "messages": messages,
        "created_at": DAY1, "updated_at": DAY2, **extra,
    }
    await db["conversations"].insert_one(doc)
    return doc["_id"]


async def _two_customers(db) -> None:
    """u1 nhắn hai ngày, u2 một ngày: 2 khách, 3 ngày, 5 tin."""
    no_source = _msg("assistant", "Dạ 200k ạ", DAY1 + timedelta(minutes=1))
    del no_source["source"]
    await _legacy(
        db, "u1",
        [
            _msg("user", "Sơn gel bao nhiêu?", DAY1),
            no_source,
            _msg("user", "Chị muốn đổi lịch", DAY2),
        ],
        state={"step": "x"}, pending_confirmation={"a": 1},
    )
    await _legacy(
        db, "u2",
        [
            _msg("assistant", "Đã giữ chỗ", DAY1, source="code"),
            _msg("user", "$messages", DAY1 + timedelta(minutes=2)),
        ],
    )


async def _days(db) -> list[dict]:
    return await db["conversation_days"].find({}).sort([("user_id", 1), ("day", 1)]).to_list(None)


async def _old(db) -> list[dict]:
    return await db["conversations"].find({}).sort("_id", 1).to_list(None)


# --- script ---------------------------------------------------------------


async def test_dry_run_counts_and_writes_nothing(test_db):
    await _two_customers(test_db)
    before = await _old(test_db)
    # `clean_db` đã tạo sẵn index: bỏ cả collection để thấy được nếu chạy thử tạo lại.
    await test_db.drop_collection("conversation_days")
    await test_db.drop_collection("migrations")
    collections = set(await test_db.list_collection_names())

    result = await migrate(test_db, apply=False)

    assert result == {"users": 2, "days": 3, "messages": 5, "added": 5}
    assert set(await test_db.list_collection_names()) == collections
    assert await test_db["conversation_days"].index_information() == {}
    assert await _old(test_db) == before


async def test_apply_moves_every_message_into_its_day(test_db):
    await _two_customers(test_db)
    before = await _old(test_db)

    result = await migrate(test_db, apply=True)

    assert result == {"users": 2, "days": 3, "messages": 5, "added": 5}
    days = await _days(test_db)
    for doc in days:
        del doc["_id"]
    assert days == [
        {
            "user_id": "u1", "day": "2026-12-20", "message_count": 2,
            "preview": "Sơn gel bao nhiêu?",
            "messages": [
                _msg("user", "Sơn gel bao nhiêu?", DAY1),
                _msg("assistant", "Dạ 200k ạ", DAY1 + timedelta(minutes=1)),
            ],
            "created_at": DAY1, "updated_at": DAY1 + timedelta(minutes=1),
        },
        {
            "user_id": "u1", "day": "2026-12-21", "message_count": 1,
            "preview": "Chị muốn đổi lịch",
            "messages": [_msg("user", "Chị muốn đổi lịch", DAY2)],
            "created_at": DAY2, "updated_at": DAY2,
        },
        {
            "user_id": "u2", "day": "2026-12-20", "message_count": 2,
            "preview": "$messages",
            "messages": [
                _msg("assistant", "Đã giữ chỗ", DAY1, source="code"),
                _msg("user", "$messages", DAY1 + timedelta(minutes=2)),
            ],
            "created_at": DAY1, "updated_at": DAY1 + timedelta(minutes=2),
        },
    ]
    assert await _old(test_db) == before
    marker = await test_db["migrations"].find_one({"_id": CONVERSATION_DAYS_MIGRATION_ID})
    assert marker["status"] == "completed"
    assert marker["started_at"] <= marker["completed_at"]


async def test_second_run_adds_nothing(test_db):
    await _two_customers(test_db)
    await migrate(test_db, apply=True)
    before = await _days(test_db)

    result = await migrate(test_db, apply=True)

    assert result == {"users": 2, "days": 3, "messages": 5, "added": 0}
    assert await _days(test_db) == before


async def test_merges_around_messages_already_in_the_new_collection(test_db):
    await ConversationService(test_db).append_turn("u1", [
        ChatMessage(role="user", content="tin mới", created_at=DAY1 + timedelta(hours=1)),
        ChatMessage(role="assistant", content="đáp mới", created_at=DAY1 + timedelta(hours=1)),
    ])
    await _legacy(test_db, "u1", [
        _msg("user", "tin cũ sớm", DAY1),
        _msg("user", "tin cũ muộn", DAY1 + timedelta(hours=2)),
    ])

    assert (await migrate(test_db, apply=True))["added"] == 2

    [doc] = await _days(test_db)
    assert [m["content"] for m in doc["messages"]] == [
        "tin cũ sớm", "tin mới", "đáp mới", "tin cũ muộn",
    ]
    assert (doc["message_count"], doc["preview"]) == (4, "tin cũ sớm")
    assert (await migrate(test_db, apply=True))["added"] == 0


async def test_identical_old_messages_are_both_kept(test_db):
    await _legacy(test_db, "u1", [_msg("user", "ok", DAY1), _msg("user", "ok", DAY1)])

    for expected_added in (2, 0):
        assert (await migrate(test_db, apply=True))["added"] == expected_added
        [doc] = await _days(test_db)
        assert [m["content"] for m in doc["messages"]] == ["ok", "ok"]


async def test_crash_midway_leaves_no_marker_and_resumes(test_db, monkeypatch):
    await _two_customers(test_db)
    real = script.split_by_day
    calls = 0

    def crash_on_second_customer(messages):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ConnectionError("boom")
        return real(messages)

    monkeypatch.setattr(script, "split_by_day", crash_on_second_customer)
    with pytest.raises(ConnectionError):
        await migrate(test_db, apply=True)
    assert {d["user_id"] for d in await _days(test_db)} == {"u1"}
    assert await test_db["migrations"].count_documents({}) == 0
    with pytest.raises(RuntimeError):
        await verify_conversations_migrated(test_db)

    monkeypatch.setattr(script, "split_by_day", real)
    assert (await migrate(test_db, apply=True))["added"] == 2
    assert [d["message_count"] for d in await _days(test_db)] == [2, 1, 2]
    await verify_conversations_migrated(test_db)


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("broken", ["no_created_at", "no_user_id", "bad_role"])
async def test_bad_document_stops_before_any_write(test_db, broken, apply):
    await _two_customers(test_db)
    message = _msg("user", SECRET, DAY1)
    if broken == "no_created_at":
        del message["created_at"]
    if broken == "bad_role":
        message["role"] = SECRET
    bad_id = await _legacy(test_db, "u3", [message])
    if broken == "no_user_id":
        await test_db["conversations"].update_one({"_id": bad_id}, {"$unset": {"user_id": ""}})

    with pytest.raises(ValueError, match=str(bad_id)) as caught:
        await migrate(test_db, apply=apply)

    assert SECRET not in str(caught.value)
    assert await _days(test_db) == []
    assert await test_db["migrations"].count_documents({}) == 0


async def test_day_cap_does_not_apply(test_db):
    # Trần tính trên số tin ĐÃ lưu, nên ngày phải đầy sẵn thì test mới có nghĩa.
    stored = [_msg("user", f"mới {i}", DAY1 + timedelta(seconds=i)) for i in range(2000)]
    await test_db["conversation_days"].insert_one({
        "user_id": "u1", "day": "2026-12-20", "messages": stored,
        "message_count": 2000, "preview": "mới 0",
        "created_at": DAY1, "updated_at": stored[-1]["created_at"],
    })
    await _legacy(test_db, "u1", [
        _msg("user", f"cũ {i}", DAY1 + timedelta(seconds=i)) for i in range(2100)
    ])

    assert (await migrate(test_db, apply=True))["added"] == 2100

    [doc] = await _days(test_db)
    assert doc["message_count"] == len(doc["messages"]) == 4100


async def test_write_during_the_run_is_caught_by_the_guard(test_db, monkeypatch):
    old_id = await _legacy(test_db, "u1", [_msg("user", "trước", DAY1)])
    real = script.split_by_day

    def old_app_writes_after_the_read(messages):
        late = now_utc()
        with MongoClient(TEST_MONGO_URI) as sync_client:
            sync_client[TEST_DB_NAME]["conversations"].update_one(
                {"_id": old_id},
                {"$push": {"messages": _msg("user", "chen giữa", late)},
                 "$set": {"updated_at": late}},
            )
        time.sleep(0.005)
        return real(messages)

    monkeypatch.setattr(script, "split_by_day", old_app_writes_after_the_read)
    assert (await migrate(test_db, apply=True))["added"] == 1
    with pytest.raises(RuntimeError, match="scripts/migrate_conversation_days.py --db"):
        await verify_conversations_migrated(test_db)

    monkeypatch.setattr(script, "split_by_day", real)
    assert (await migrate(test_db, apply=True))["added"] == 1
    await verify_conversations_migrated(test_db)


@pytest.mark.parametrize("side", ["conversations", "conversation_days"])
async def test_malformed_message_traceback_has_no_customer_text(test_db, side):
    good, bad = _msg("user", "ok", DAY1), _msg(SECRET, SECRET, DAY1)
    bad_id = await _legacy(test_db, "u1", [bad if side == "conversations" else good])
    if side == "conversation_days":
        bad_id = ObjectId()
        await test_db["conversation_days"].insert_one(
            {"_id": bad_id, "user_id": "u1", "day": "2026-12-20", "messages": [bad]}
        )

    with pytest.raises(ValueError) as caught:
        await migrate(test_db, apply=True)

    printed = "".join(traceback.format_exception(caught.value))
    assert f"{side} _id={bad_id} message #0 has invalid role" in printed
    assert SECRET not in printed
    assert await test_db["migrations"].count_documents({}) == 0


async def test_repeated_user_id_stops_before_any_write(test_db):
    old = test_db["conversations"]
    unique = {
        name: info["key"] for name, info in (await old.index_information()).items()
        if info["key"] == [("user_id", 1)] and info.get("unique")
    }
    for name in unique:
        await old.drop_index(name)
    try:
        first = await _legacy(test_db, "u1", [_msg("user", "một", DAY1)])
        second = await _legacy(test_db, "u1", [_msg("user", "hai", DAY1)])

        with pytest.raises(ValueError) as caught:
            await migrate(test_db, apply=True)

        assert str(first) in str(caught.value) and str(second) in str(caught.value)
        assert await _days(test_db) == []
        assert await test_db["migrations"].count_documents({}) == 0
    finally:
        await old.delete_many({})
        for name, key in unique.items():
            await old.create_index(key, unique=True, name=name)


@pytest.mark.parametrize("apply", [False, True])
async def test_missing_old_collection_stops_and_creates_nothing(test_db, apply):
    mistyped = test_db.client[f"{TEST_DB_NAME}_typo"]
    try:
        with pytest.raises(RuntimeError, match=f"no `conversations` collection.*{mistyped.name}"):
            await migrate(mistyped, apply=apply)
        assert mistyped.name not in await test_db.client.list_database_names()
    finally:
        await test_db.client.drop_database(mistyped.name)


async def test_existing_but_empty_old_collection_is_migrated(test_db):
    await test_db.drop_collection("conversations")
    await test_db.create_collection("conversations")

    result = await migrate(test_db, apply=True)

    assert result == {"users": 0, "days": 0, "messages": 0, "added": 0}
    marker = await test_db["migrations"].find_one({"_id": CONVERSATION_DAYS_MIGRATION_ID})
    assert marker["status"] == "completed"


@pytest.mark.parametrize("apply, mode", [(False, "dry-run"), (True, "apply")])
async def test_target_is_printed_before_any_work_without_credentials(capsys, apply, mode):
    """Tài khoản sai: lệnh đầu tiên gửi tới MongoDB đã lỗi, nên dòng in ra
    chắc chắn có trước mọi việc."""
    client = AsyncIOMotorClient(
        "mongodb://secret-user:secret-pass@localhost:27017/?directConnection=true", tz_aware=True,
    )
    try:
        with pytest.raises(OperationFailure):
            await migrate(client[TEST_DB_NAME], apply=apply)
    finally:
        client.close()

    captured = capsys.readouterr()
    assert captured.out == f"target db={TEST_DB_NAME} host=localhost:27017 mode={mode}\n"
    assert "secret" not in captured.out + captured.err


async def test_lost_message_fails_the_final_check(test_db, monkeypatch):
    await _two_customers(test_db)
    real = script.day_append_pipeline
    monkeypatch.setattr(
        script, "day_append_pipeline",
        lambda entries, **kwargs: real(entries[:-1], **kwargs),
    )

    with pytest.raises(RuntimeError, match="u1"):
        await migrate(test_db, apply=True)

    assert await test_db["migrations"].count_documents({}) == 0


async def test_output_has_no_customer_text(test_db, capsys):
    await _legacy(test_db, "u1", [_msg("user", SECRET, DAY1)])

    await migrate(test_db, apply=False)
    await migrate(test_db, apply=True)

    captured = capsys.readouterr()
    assert "messages=1" in captured.out
    assert SECRET not in captured.out + captured.err


# --- startup guard --------------------------------------------------------


async def test_guard_passes_without_the_old_collection(test_db):
    await test_db.drop_collection("conversations")
    await verify_conversations_migrated(test_db)


async def test_guard_passes_when_no_old_messages(test_db):
    await verify_conversations_migrated(test_db)
    await _legacy(test_db, "u1", [])
    await verify_conversations_migrated(test_db)


async def test_guard_refuses_unmigrated_messages(test_db):
    await _legacy(test_db, "u1", [_msg("user", SECRET, DAY1)])

    with pytest.raises(RuntimeError) as caught:
        await verify_conversations_migrated(test_db)

    assert "scripts/migrate_conversation_days.py --db" in str(caught.value)
    assert SECRET not in str(caught.value)


@pytest.mark.parametrize("tz_aware", [True, False])
async def test_guard_catches_writes_by_the_old_app_after_migration(test_db, tz_aware):
    client = AsyncIOMotorClient(TEST_MONGO_URI, tz_aware=tz_aware)
    try:
        guard_db = client[TEST_DB_NAME]
        old_id = await _legacy(test_db, "u1", [_msg("user", "trước", DAY1)])
        await migrate(test_db, apply=True)
        await verify_conversations_migrated(guard_db)

        late = now_utc()
        await test_db["conversations"].update_one(
            {"_id": old_id},
            {"$push": {"messages": _msg("user", "ghi thêm", late)}, "$set": {"updated_at": late}},
        )
        with pytest.raises(RuntimeError, match="scripts/migrate_conversation_days.py --db"):
            await verify_conversations_migrated(guard_db)

        # Mốc giờ chính xác tới ms: lần chạy lại phải bắt đầu ở ms sau.
        await asyncio.sleep(0.005)
        assert (await migrate(test_db, apply=True))["added"] == 1
        await verify_conversations_migrated(guard_db)
        contents = [m["content"] for d in await _days(test_db) for m in d["messages"]]
        assert contents == ["trước", "ghi thêm"]
    finally:
        client.close()


async def test_app_startup_runs_the_guard_before_creating_indexes(test_db, monkeypatch):
    """Lifespan chạy trên DB test; `ensure_indexes` giả ném lỗi để không bao
    giờ đi tiếp tới checkpointer hay bot, dù thiếu lệnh gọi chặn."""
    await _legacy(test_db, "u1", [_msg("user", "tin cũ", DAY1)])

    async def connect_to_test_db(**_):
        return SimpleNamespace(get_client=lambda: test_db.client, get_database=lambda: test_db)

    async def must_not_run(_db):
        raise AssertionError("ensure_indexes ran before the guard")

    monkeypatch.setattr(main, "create_mongodb_connection", connect_to_test_db)
    monkeypatch.setattr(database, "ensure_indexes", must_not_run)

    # App riêng: lifespan ghi vào `app.state`, không đụng app chung của bộ test.
    with pytest.raises(RuntimeError, match="scripts/migrate_conversation_days.py --db"):
        async with main.lifespan(main.FastAPI()):
            pass
