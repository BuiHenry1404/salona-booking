"""TDD cho Task 2 — hai lượt cùng mở một document ngày trong
`conversation_days` (Task 1) không được để lượt nào lỗi hay mất tin.

Đã đo bằng probe thủ công (session A giữ transaction mở đã ghi, chưa commit;
session B tự `start_transaction` — không qua `with_transaction` — ghi cùng
document): MongoDB báo `pymongo.errors.OperationFailure` mã **112**
(`codeName: WriteConflict`, nhãn `TransientTransactionError`), KHÔNG PHẢI
`DuplicateKeyError`. `with_transaction` đã tự chạy lại mọi lỗi mang nhãn
`TransientTransactionError`, nên ca này không cần `complete` làm gì thêm —
test đầu tiên dưới đây xanh ngay cả trước khi có vòng lặp chạy lại.

Vòng lặp chạy lại trong `complete` là lưới an toàn cho ca hiếm hơn: unique
index `uniq_user_day` báo trùng bằng `DuplicateKeyError` (11000) thay vì
`WriteConflict` — ba test còn lại dựng ca đó bằng cách giả lập lỗi thẳng từ
`append_turn`.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest
import structlog.testing
from pymongo.errors import DuplicateKeyError

from app.agents.salon.shared.ledger import TurnLedger
from app.core.clock import now_utc
from app.models.conversation import ChatMessage
from app.services.conversation import (
    MAX_MESSAGES_PER_DAY,
    ConversationService,
    day_append_pipeline,
    split_by_day,
)


async def _start_turn(ledger, *, user_id, asked_at):
    turn_id = str(uuid.uuid4())
    await ledger.start(
        turn_id=turn_id, user_id=user_id, thread_id=str(uuid.uuid4()),
        asked_at=asked_at, kind="typed",
    )
    return turn_id


async def test_two_first_turns_of_a_day_keep_four_messages(test_db, monkeypatch):
    """Phiên A giữ transaction mở (đã ghi, chưa commit) trong khi lượt B chạy
    `complete`: B phải đợi A xong chứ không được lỗi hay mất tin."""
    ledger = TurnLedger(test_db)
    service = ConversationService(test_db)
    user_id = str(uuid.uuid4())
    asked_at = now_utc()
    turn_b = await _start_turn(ledger, user_id=user_id, asked_at=asked_at)

    import app.services.conversation as conversation_module
    real_append_turn = conversation_module.ConversationService.append_turn
    reached_append_turn = asyncio.Event()

    async def _noting_append_turn(self, *args, **kwargs):
        reached_append_turn.set()
        return await real_append_turn(self, *args, **kwargs)

    monkeypatch.setattr(conversation_module.ConversationService, "append_turn", _noting_append_turn)

    task_b = None
    try:
        async with await test_db.client.start_session() as session_a:
            session_a.start_transaction()
            # Bypass the monkeypatch for A's own write — only B's write
            # (through `complete`) should set `reached_append_turn`. A's
            # write must return (uncommitted) before B even starts, or B
            # could win the race and finish before A ever conflicts with it.
            await real_append_turn(service, user_id, [
                ChatMessage(role="user", content="câu hỏi A", created_at=asked_at),
                ChatMessage(role="assistant", content="a", created_at=asked_at),
            ], session=session_a)

            task_b = asyncio.create_task(ledger.complete(
                turn_b, {"answer": "b"}, facts=[], ended_by="answer", source="llm",
                customer_text="câu hỏi B", answered_at=asked_at,
            ))
            await asyncio.wait_for(reached_append_turn.wait(), timeout=10)
            assert not task_b.done()

            await session_a.commit_transaction()

        await asyncio.wait_for(task_b, timeout=10)
    finally:
        if task_b is not None:
            task_b.cancel()

    docs = [doc async for doc in test_db["conversation_days"].find({"user_id": user_id})]
    assert len(docs) == 1
    assert len(docs[0]["messages"]) == 4

    record_b = await ledger.record(turn_b)
    assert record_b.complete == {"answer": "b"}


async def test_duplicate_day_reruns_the_whole_transaction(test_db, monkeypatch):
    ledger = TurnLedger(test_db)
    user_id = str(uuid.uuid4())
    asked_at = now_utc()
    turn_id = await _start_turn(ledger, user_id=user_id, asked_at=asked_at)

    import app.services.conversation as conversation_module
    real_append_turn = conversation_module.ConversationService.append_turn
    calls = {"count": 0}

    async def flaky_append_turn(self, *args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise DuplicateKeyError("dup", 11000, {"keyPattern": {"user_id": 1, "day": 1}})
        return await real_append_turn(self, *args, **kwargs)

    monkeypatch.setattr(conversation_module.ConversationService, "append_turn", flaky_append_turn)

    with structlog.testing.capture_logs() as logs:
        await ledger.complete(
            turn_id, {"answer": "ok"}, facts=[], ended_by="answer", source="llm",
            customer_text="câu hỏi", answered_at=asked_at,
        )

    assert calls["count"] == 2
    doc = await test_db["conversation_days"].find_one({"user_id": user_id})
    assert len(doc["messages"]) == 2
    record = await ledger.record(turn_id)
    assert record.complete == {"answer": "ok"}

    [retry_log] = [log for log in logs if log["event"] == "chat_history_day_retry"]
    assert retry_log["extra"] == {"turn_id": turn_id, "attempt": 0}


async def test_duplicate_day_gives_up_after_three_attempts(test_db, monkeypatch):
    ledger = TurnLedger(test_db)
    user_id = str(uuid.uuid4())
    asked_at = now_utc()
    turn_id = await _start_turn(ledger, user_id=user_id, asked_at=asked_at)

    import app.services.conversation as conversation_module
    calls = {"count": 0}

    async def always_dup(self, *args, **kwargs):
        calls["count"] += 1
        raise DuplicateKeyError("dup", 11000, {"keyPattern": {"user_id": 1, "day": 1}})

    monkeypatch.setattr(conversation_module.ConversationService, "append_turn", always_dup)

    with pytest.raises(DuplicateKeyError):
        await ledger.complete(
            turn_id, {"answer": "ok"}, facts=[], ended_by="answer", source="llm",
            customer_text="câu hỏi", answered_at=asked_at,
        )

    assert calls["count"] == 3
    record = await ledger.record(turn_id)
    assert record.complete is None


async def test_other_duplicate_keys_are_not_retried(test_db, monkeypatch):
    ledger = TurnLedger(test_db)
    user_id = str(uuid.uuid4())
    asked_at = now_utc()
    turn_id = await _start_turn(ledger, user_id=user_id, asked_at=asked_at)

    import app.services.conversation as conversation_module
    calls = {"count": 0}

    async def other_dup(self, *args, **kwargs):
        calls["count"] += 1
        raise DuplicateKeyError("dup", 11000, {"keyPattern": {"turn_id": 1}})

    monkeypatch.setattr(conversation_module.ConversationService, "append_turn", other_dup)

    with pytest.raises(DuplicateKeyError):
        await ledger.complete(
            turn_id, {"answer": "ok"}, facts=[], ended_by="answer", source="llm",
            customer_text="câu hỏi", answered_at=asked_at,
        )

    assert calls["count"] == 1


async def test_a_full_day_still_saves_the_reply(test_db):
    """Ngày đã đầy thì lịch sử bỏ lượt này, nhưng câu trả lời vẫn phải lưu và tới khách."""
    ledger = TurnLedger(test_db)
    user_id = str(uuid.uuid4())
    asked_at = now_utc()
    day, = split_by_day([ChatMessage(role="user", content="x", created_at=asked_at)])
    entries = [ChatMessage(role="user", content="x", created_at=asked_at).model_dump()] * MAX_MESSAGES_PER_DAY
    await test_db["conversation_days"].update_one(
        {"user_id": user_id, "day": day},
        day_append_pipeline(entries, created_at=asked_at, updated_at=asked_at, cap=None), upsert=True,
    )
    turn_id = await _start_turn(ledger, user_id=user_id, asked_at=asked_at)

    returned = await ledger.complete(
        turn_id, {"answer": "ok"}, facts=[], ended_by="answer", source="llm",
        customer_text="câu hỏi", answered_at=asked_at,
    )

    assert returned == {"answer": "ok"}
    assert (await ledger.record(turn_id)).complete == {"answer": "ok"}
    doc = await test_db["conversation_days"].find_one({"user_id": user_id})
    assert doc["message_count"] == MAX_MESSAGES_PER_DAY
