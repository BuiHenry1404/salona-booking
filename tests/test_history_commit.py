"""TDD cho Task 2 — hai lượt cùng mở một document ngày trong
`conversation_days` (Task 1) không được để lượt nào lỗi hay mất tin.

`TurnLedger.complete` bọc `write` trong `with_transaction`: MongoDB tự chạy
lại khi gặp `WriteConflict` (viết chồng lên cùng document trong hai
transaction). Nhưng khi `append_turn` tạo document ngày bằng upsert
(`{"user_id": ..., "day": ...}`), hai transaction đang MỞ cùng lúc có thể cả
hai đều không thấy document ngày của nhau tồn tại và cùng cố upsert — MongoDB
chặn bằng unique index `uniq_user_day`, ném `DuplicateKeyError` (11000), KHÔNG
PHẢI `WriteConflict` — nên `with_transaction` không tự chạy lại. `complete`
phải tự bắt lỗi này và chạy lại cả transaction.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest
from pymongo.errors import DuplicateKeyError

from app.agents.salon.shared.ledger import TurnLedger
from app.core.clock import now_utc
from app.models.conversation import ChatMessage
from app.services.conversation import ConversationService


async def _start_turn(ledger, *, user_id, asked_at):
    turn_id = str(uuid.uuid4())
    await ledger.start(
        turn_id=turn_id, user_id=user_id, thread_id=str(uuid.uuid4()),
        asked_at=asked_at, kind="typed",
    )
    return turn_id


async def test_two_first_turns_of_a_day_keep_four_messages(test_db):
    """Phiên A giữ transaction mở (đã ghi, chưa commit) trong khi lượt B chạy
    `complete`: B phải đợi A xong chứ không được lỗi hay mất tin."""
    ledger = TurnLedger(test_db)
    service = ConversationService(test_db)
    user_id = str(uuid.uuid4())
    asked_at = now_utc()
    turn_a = await _start_turn(ledger, user_id=user_id, asked_at=asked_at)
    turn_b = await _start_turn(ledger, user_id=user_id, asked_at=asked_at)

    session_a = await test_db.client.start_session()
    session_a.start_transaction()
    await service.append_turn(user_id, [
        ChatMessage(role="user", content="câu hỏi A", created_at=asked_at),
        ChatMessage(role="assistant", content="a", created_at=asked_at),
    ], session=session_a)

    task_b = asyncio.create_task(ledger.complete(
        turn_b, {"answer": "b"}, facts=[], ended_by="answer", source="llm",
        customer_text="câu hỏi B", answered_at=asked_at,
    ))
    await asyncio.sleep(0.2)
    assert not task_b.done()

    await session_a.commit_transaction()
    await session_a.end_session()
    await asyncio.wait_for(task_b, timeout=10)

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

    await ledger.complete(
        turn_id, {"answer": "ok"}, facts=[], ended_by="answer", source="llm",
        customer_text="câu hỏi", answered_at=asked_at,
    )

    assert calls["count"] == 2
    doc = await test_db["conversation_days"].find_one({"user_id": user_id})
    assert len(doc["messages"]) == 2
    record = await ledger.record(turn_id)
    assert record.complete == {"answer": "ok"}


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
