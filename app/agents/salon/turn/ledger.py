"""`salon_turns` — một doc/lượt, ledger của bản thiết kế subagents mới.

Collection mới hoàn toàn, không trộn với `turn_ledger` của gói agent cũ (đã
xoá ở Task 16; ledger cũ chỉ được đọc để đối chiếu cách làm).
Mỗi lượt có một bản ghi: `start()` tạo doc; `add_facts`/`set_decision`/
`finish`/`mark_announced` cập nhật nó trong lúc lượt chạy; `record`/
`unannounced`/`service_facts` là các cách đọc lại cho orchestrator và agent
con dùng ở lượt sau.

TTL theo `settings.orch_ledger_ttl_days` chỉ dọn rác định kỳ, không phải
nguồn sự thật của hạn đề xuất (đó là `proposals.expires_at`).
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from hashlib import sha256
from typing import Literal, Optional, Sequence

from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, TypeAdapter
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.agents.salon.shared.schemas import (
    PendingOutcome,
    ServiceFact,
    TurnFact,
    UnannouncedDecision,
)
from app.core.clock import to_local
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

LEDGER_COLLECTION = "salon_turns"

EndedBy = Literal["answer", "fallback", "limit", "error", "stale_button", "button"]

_FactAdapter = TypeAdapter(TurnFact)

# R0 nhìn lại ngần này (review F8: thay cho "cùng ngày").
_UNANNOUNCED_WINDOW = timedelta(hours=24)

# Mỗi tiến trình chỉ tạo index một lần/DB (id(db) đủ phân biệt — test dùng
# một kết nối Motor mới mỗi `test_db`, process thật chỉ có một db).
_indexed_dbs: set[int] = set()


class TurnRecord(BaseModel):
    turn_id: str
    user_id: str
    thread_id: str
    day: date
    asked_at: datetime
    kind: Literal["typed", "button"]
    facts: list[TurnFact] = []
    decision: Optional[PendingOutcome] = None
    ended_by: Optional[EndedBy] = None
    answer_source: Optional[Literal["llm", "code"]] = None
    announced: bool = False
    client_message_id: str | None = None
    request: dict | None = None
    interrupt_id: str | None = None
    bound_interrupt_id: str | None = None
    execution_interrupt_id: str | None = None
    execution_proposal_id: str | None = None
    complete: dict | None = None


async def _ensure_indexes(db: AsyncIOMotorDatabase) -> None:
    key = id(db)
    if key in _indexed_dbs:
        return
    collection = db[LEDGER_COLLECTION]
    await collection.create_index(
        "created_at", expireAfterSeconds=settings.orch_ledger_ttl_days * 86400
    )
    await collection.create_index([("user_id", 1), ("day", 1), ("asked_at", 1)])
    await collection.create_index("thread_id")
    _indexed_dbs.add(key)


def _warn_if_missing(result, turn_id: str, method: str) -> None:
    """Ghi gọi sau `start()` không bao giờ nên trật — không upsert (sẽ tạo
    doc thiếu `user_id`/`thread_id`/`day`), chỉ cảnh báo để lộ lỗi gọi sai
    thứ tự."""
    if result.matched_count == 0:
        logger.warning("ledger_turn_missing", extra={"turn_id": turn_id, "method": method})


class TurnLedger:
    """Repository `salon_turns` — không giữ trạng thái ngoài `db` (stateless,
    Ruling R3: tool của Task 11 tự dựng `TurnLedger(db)` khi cần)."""

    def __init__(self, db: AsyncIOMotorDatabase):
        self._db = db
        self._collection = db[LEDGER_COLLECTION]

    @staticmethod
    def _initial(turn_id, user_id, thread_id, asked_at, kind):
        return {"turn_id": turn_id, "user_id": user_id, "thread_id": thread_id,
                "day": to_local(asked_at).date().isoformat(), "asked_at": asked_at, "kind": kind,
                "facts": [], "decision": None, "ended_by": None, "answer_source": None,
                "announced": False, "created_at": asked_at}

    async def start(
        self, *, turn_id: str, user_id: str, thread_id: str, asked_at: datetime, kind: str
    ) -> None:
        await _ensure_indexes(self._db)
        doc = self._initial(turn_id, user_id, thread_id, asked_at, kind)
        await self._collection.update_one({"turn_id": turn_id}, {"$setOnInsert": doc}, upsert=True)

    async def binding(self, user_id: str, client_message_id: str) -> dict | None:
        return await self._collection.find_one({"user_id": user_id, "client_message_id": client_message_id,
                                                "implicit_binding": True})

    @staticmethod
    def identity(user_id: str, thread_id: str, interrupt_id: str | None, client_message_id: str) -> str:
        key = json.dumps([user_id, thread_id, interrupt_id, client_message_id], separators=(",", ":"))
        return sha256(key.encode()).hexdigest()

    async def reserve(self, *, user_id: str, thread_id: str, interrupt_id: str | None,
                      client_message_id: str, request: dict, implicit: bool, asked_at: datetime,
                      open_thread: bool = False, previous_thread_id: str | None = None) -> dict:
        await _ensure_indexes(self._db)
        turn_id = self.identity(user_id, thread_id, interrupt_id, client_message_id)
        doc = self._initial(turn_id, user_id, thread_id, asked_at,
                            "typed" if request["action"] == "message" else "button")
        doc.update(client_message_id=client_message_id, interrupt_id=interrupt_id, request=request,
                   implicit_binding=implicit, open_thread=open_thread, previous_thread_id=previous_thread_id)
        try:
            return await self._collection.find_one_and_update(
                {"turn_id": turn_id}, {"$setOnInsert": doc}, upsert=True, return_document=ReturnDocument.AFTER)
        except DuplicateKeyError:
            winner = await self.binding(user_id, client_message_id) if implicit else None
            return winner or await self._collection.find_one({"turn_id": turn_id})

    async def ordinary(self, turn_id: str, checkpoint_id: str | None) -> None:
        await self._collection.update_one({"turn_id": turn_id, "dispatch_mode": {"$exists": False}},
            {"$set": {"dispatch_mode": "ordinary", "dispatch_checkpoint_id": checkpoint_id}})

    async def execution(self, turn_id: str, current: dict, original_id: str) -> None:
        await self._collection.update_one({"turn_id": turn_id}, [{"$set": {
            "dispatch_mode": "resume",
            "bound_interrupt_id": {"$ifNull": ["$bound_interrupt_id", {"$literal": original_id}]},
            "execution_interrupt_id": {"$literal": current["id"]},
            "execution_proposal_id": {"$literal": current["value"]["proposal_id"]},
        }}])

    async def reservation(self, turn_id: str) -> dict | None:
        return await self._collection.find_one({"turn_id": turn_id})

    async def complete(self, turn_id: str, payload: dict, *, facts, ended_by, source,
                       customer_text: str, answered_at: datetime) -> dict:
        """Publish the replay envelope and the two visible history messages in one transaction."""
        async def write(session):
            record = await self._collection.find_one_and_update(
                {"turn_id": turn_id, "complete": {"$exists": False}},
                {"$set": {"complete": payload, "ended_by": ended_by, "answer_source": source,
                          "facts": [_FactAdapter.dump_python(f, mode="json") for f in facts]}},
                session=session)
            if record is None:
                saved = await self._collection.find_one({"turn_id": turn_id}, session=session)
                return saved["complete"]
            if ended_by == "stale_button":
                return payload
            from app.services.conversation import ConversationService
            history = ConversationService(self._db)
            await history.append(record["user_id"], "user", customer_text,
                                 created_at=record["asked_at"], session=session)
            await history.append(record["user_id"], "assistant", payload["answer"], source=source,
                                 created_at=answered_at, session=session)
            return payload

        async with await self._db.client.start_session() as session:
            return await session.with_transaction(write)

    async def add_facts(self, turn_id: str, facts: Sequence[TurnFact]) -> None:
        if not facts:
            return
        result = await self._collection.update_one(
            {"turn_id": turn_id},
            {"$push": {"facts": {"$each": [_FactAdapter.dump_python(f, mode="json") for f in facts]}}},
        )
        _warn_if_missing(result, turn_id, "add_facts")

    async def set_decision(self, turn_id: str, outcome: PendingOutcome, *, session=None) -> None:
        """`session`: `decide.apply_decision` (Task 11) ghi outcome CHUNG
        transaction với lệnh ghi lịch/đề xuất — cả hai cùng có hoặc cùng
        không (abort transaction = quyết định cũng biến mất)."""
        result = await self._collection.update_one(
            {"turn_id": turn_id},
            {"$set": {"decision": outcome.model_dump(mode="json")}},
            session=session,
        )
        _warn_if_missing(result, turn_id, "set_decision")

    async def finish(self, turn_id: str, *, ended_by: EndedBy, answer_source: str) -> None:
        result = await self._collection.update_one(
            {"turn_id": turn_id},
            {"$set": {"ended_by": ended_by, "answer_source": answer_source}},
        )
        _warn_if_missing(result, turn_id, "finish")

    async def mark_announced(self, turn_id: str) -> None:
        result = await self._collection.update_one(
            {"turn_id": turn_id}, {"$set": {"announced": True}}
        )
        _warn_if_missing(result, turn_id, "mark_announced")

    async def unmark_announced(self, turn_id: str) -> None:
        """Hoàn lại `mark_announced` khi câu báo chưa tới khách (lượt bị huỷ
        trước `complete`) — để R0 báo lại ở lượt sau (Ruling R14)."""
        result = await self._collection.update_one(
            {"turn_id": turn_id}, {"$set": {"announced": False}}
        )
        _warn_if_missing(result, turn_id, "unmark_announced")

    async def unannounced(
        self, user_id: str, *, now: datetime, exclude_turn_id: Optional[str] = None,
    ) -> UnannouncedDecision | None:
        """Quyết định duyệt / thất bại mới nhất chưa báo khách (R0), trong 24 giờ
        trước `now` — không theo "cùng ngày": lượt sau sang ngày khác vẫn phải
        báo (review F8). `exclude_turn_id` (lượt đang chạy) bị bỏ qua: quyết
        định của chính lượt này do câu của lượt báo, và nó không được che một
        quyết định cũ hơn chưa báo."""
        query: dict = {
            "user_id": user_id,
            "asked_at": {"$gte": now - _UNANNOUNCED_WINDOW},
            "decision.outcome": {"$in": ["approved", "failed"]},
            "announced": False,
        }
        if exclude_turn_id is not None:
            query["turn_id"] = {"$ne": exclude_turn_id}
        doc = await self._collection.find_one(query, sort=[("asked_at", -1)])
        if doc is None:
            return None
        decision = PendingOutcome.model_validate(doc["decision"])
        return UnannouncedDecision(
            turn_id=doc["turn_id"],
            outcome=decision.outcome,  # type: ignore[arg-type]  # đã lọc bằng query ở trên
            proposal_kind=decision.kind,
            at=decision.at,
            error=decision.error,
        )

    async def decision_for_turn(self, *, user_id: str, thread_id: str, turn_id: str) -> TurnRecord | None:
        doc = await self._collection.find_one({
            "user_id": user_id, "thread_id": thread_id, "turn_id": turn_id, "decision.outcome": {"$exists": True},
        })
        return TurnRecord.model_validate(doc) if doc else None

    async def decision_for_proposal(self, *, user_id: str, thread_id: str, proposal_id: str,
                                    outcome: str) -> TurnRecord | None:
        doc = await self._collection.find_one(
            {"user_id": user_id, "thread_id": thread_id, "decision.proposal_id": proposal_id,
             "decision.outcome": outcome}, sort=[("asked_at", 1)],
        )
        return TurnRecord.model_validate(doc) if doc else None

    async def record(self, turn_id: str) -> TurnRecord | None:
        doc = await self._collection.find_one({"turn_id": turn_id})
        if doc is None:
            return None
        return TurnRecord.model_validate(
            {**doc, "day": date.fromisoformat(doc["day"])}
        )

    async def service_facts(self, *, thread_id: str) -> list[ServiceFact]:
        """`ServiceFact` ĐÃ CHỐT (`identified`) của mọi lượt trong thread, mỗi
        `service_id` một bản mới nhất — duyệt theo thứ tự `asked_at` tăng dần
        nên bản ghi sau đè bản trước. Dịch vụ chỉ được tra / liệt kê (bảng giá,
        ứng viên) không tính (Ruling R16)."""
        cursor = self._collection.find({"thread_id": thread_id}).sort("asked_at", 1)
        latest: dict[str, ServiceFact] = {}
        async for doc in cursor:
            for raw in doc.get("facts", []):
                if raw.get("kind") != "service":
                    continue
                fact = ServiceFact.model_validate(raw)
                if fact.identified:
                    latest[fact.service_id] = fact
        return list(latest.values())
