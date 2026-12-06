"""Chạy một kịch bản trên DB eval: dọn DB, dựng bối cảnh, chạy từng lượt, chụp
dữ kiện sau lượt, chấm.

`turn_fn` mặc định là `run_turn` thật (gọi Azure). Test truyền hàm giả.
DB eval PHẢI khác DB dev — `scripts/eval_langfuse.py` kiểm điều đó.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, AsyncIterator, Callable, Optional
from uuid import uuid4

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.checkpoint import get_checkpointer
from app.agents.salon import ResumeAction, run_turn
from app.agents.salon.turn.ledger import LEDGER_COLLECTION
from app.core.clock import TZ, now_utc, to_local
from app.core.config import settings
from app.infrastructure.database import ensure_indexes
from app.models.service import Service
from app.models.user import User
from app.services.appointment import AppointmentService
from app.services.auth import AuthService
from app.services.service_catalog import ServiceCatalogService
from app.services.shop import ShopService
from evals.checks import Check, CheckContext, ProposalSeen, TurnRecord, check_turn
from evals.scenarios import Scenario, Slot
from scripts.seed_services import DATA_PATH

# Mọi collection một kịch bản có thể để lại dấu. Dọn hết trước MỖI kịch bản:
# tiệm phục vụ từng khách một, lịch của kịch bản trước sẽ chặn giờ kịch bản sau.
EVAL_COLLECTIONS = (
    "appointments", "checkpoint_writes", "checkpoints", "conversation_threads",
    "conversations", "proposals", "rate_limits", "refresh_tokens",
    "salon_memories", LEDGER_COLLECTION, "services", "users",
)
CUSTOMER_PHONE = "0911000001"
OTHER_PHONE = "0911000002"
EVAL_PASSWORD = "eval-Password-1"

TurnFn = Callable[..., AsyncIterator[Any]]


@dataclass
class TurnResult:
    record: TurnRecord
    checks: list[Check]

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks)


@dataclass
class ScenarioRun:
    scenario_id: str
    today: date
    turns: list[TurnResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(turn.passed for turn in self.turns)

    def to_output(self) -> dict:
        """`output` của experiment item: transcript + kết quả chấm từng lượt."""
        return {
            "scenario": self.scenario_id,
            "today": self.today.isoformat(),
            "passed": self.passed,
            "turns": [
                {
                    "action": t.record.action,
                    "answer": t.record.answer,
                    "source": t.record.source,
                    "error": t.record.error,
                    "tools": t.record.tools,
                    "seconds": round(t.record.seconds, 2),
                    "checks": [{"name": c.name, "passed": c.passed, "detail": c.detail}
                               for c in t.checks],
                }
                for t in self.turns
            ],
        }


async def reset_db(db: AsyncIOMotorDatabase) -> None:
    for name in EVAL_COLLECTIONS:
        await db[name].delete_many({})
    await db["shop_status"].update_one(
        {"_id": "singleton"},
        {"$set": {"is_busy": False, "busy_until": None, "updated_at": now_utc()}}, upsert=True)
    await ensure_indexes(db)
    await ShopService(db).set_hours("08:00", "19:00", [])     # qua service: cập nhật cả cache
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    await ServiceCatalogService(db).upsert_many([Service(**row) for row in raw])


def _local_start(today: date, slot: Slot) -> datetime:
    hour, minute = (int(part) for part in slot.time.split(":"))
    return datetime.combine(slot.day.resolve(today), datetime.min.time(), tzinfo=TZ).replace(
        hour=hour, minute=minute)


async def prepare(db: AsyncIOMotorDatabase, scenario: Scenario, today: date) -> User:
    """Dọn DB rồi dựng: giờ mở cửa / ngày nghỉ, khách của kịch bản, lịch sẵn của
    khách (`own`), và lịch của khách khác (`blocked`)."""
    await reset_db(db)
    if scenario.closed_weekdays:
        # Kịch bản: 0 = thứ Hai; `shop_hours.closed_days`: 0 = Chủ nhật.
        await ShopService(db).set_hours(
            "08:00", "19:00", sorted((day + 1) % 7 for day in scenario.closed_weekdays))
    auth = AuthService(db)
    appointments = AppointmentService(db)
    customer = await auth.create_user(CUSTOMER_PHONE, EVAL_PASSWORD, scenario.customer.full_name)
    if scenario.own:
        ids = {doc["name"]: doc["id"] async for doc in db["services"].find({}, {"id": 1, "name": 1})}
        for own in scenario.own:
            if own.service is not None and own.service not in ids:
                raise ValueError(f"{scenario.id}: dịch vụ {own.service!r} không có trong danh mục")
            await appointments.create(
                customer, _local_start(today, own), "Lịch có sẵn (eval)", created_via="admin",
                service_ids=[ids[own.service]] if own.service else None)
    if scenario.blocked:
        other = await auth.create_user(OTHER_PHONE, EVAL_PASSWORD, "Khách khác")
        for slot in scenario.blocked:
            await appointments.create(other, _local_start(today, slot), "Lịch chặn (eval)")
    return customer


async def _service_names(db: AsyncIOMotorDatabase) -> dict[str, str]:
    names: dict[str, str] = {}
    # Đề xuất lưu dịch vụ theo mã danh mục (`id`, vd "nail-son-gel"), không theo `_id`.
    async for doc in db["services"].find({}, {"id": 1, "name": 1}):
        names[str(doc["_id"])] = doc["name"]
        if doc.get("id"):
            names[doc["id"]] = doc["name"]
    return names


async def check_context(db: AsyncIOMotorDatabase, today: date) -> CheckContext:
    prices: dict[str, tuple[int, int]] = {}
    async for doc in db["services"].find({}, {"name": 1, "price_min": 1, "price_max": 1}):
        prices[doc["name"]] = (doc["price_min"], doc["price_max"])
    phone = "".join(ch for ch in settings.shop_phone if ch.isdigit())
    return CheckContext(today=today, prices=prices, shop_phone_digits=phone)


def _hhmm(moment: datetime) -> str:
    return to_local(moment).strftime("%Y-%m-%dT%H:%M")


async def _snapshot(db: AsyncIOMotorDatabase, user_id: str, since: datetime,
                    record: TurnRecord, *, thread_id: str | None, turn_id: str | None) -> None:
    ledger = await db[LEDGER_COLLECTION].find_one(
        {"user_id": user_id, "thread_id": thread_id, "turn_id": turn_id})
    if ledger and ledger.get("thread_id"):
        scope = {"user_id": user_id, "thread_id": ledger["thread_id"]}
        names = await _service_names(db)
        async for doc in db["proposals"].find(
                {**scope, "created_at": {"$gte": since}}, sort=[("created_at", 1)]):
            record.proposals_created.append(ProposalSeen(
                kind=doc["kind"], start_local=_hhmm(doc["start_at"]),
                service_names=[names.get(str(sid), str(sid)) for sid in (doc.get("service_ids") or [])]))
        record.pending = await db["proposals"].count_documents({**scope, "status": "pending"})
    async for doc in db["appointments"].find({"user_id": user_id, "status": "booked"},
                                             sort=[("start_at", 1)]):
        record.booked.append(_hhmm(doc["start_at"]))
    if ledger:
        checkpoint = await get_checkpointer().aget_tuple({"configurable": {"thread_id": thread_id}})
        values = checkpoint.checkpoint["channel_values"] if checkpoint else {}
        if values.get("turn_id") == turn_id:
            qfs: list[str] = []
            for m in values.get("messages") or []:
                art = getattr(m, "artifact", None)
                if isinstance(art, dict) and art.get("turn_id") == turn_id:
                    qfs.extend(art.get("question_fields") or [])
            record.booking_asks = list(dict.fromkeys(qfs))
    user_doc = await db["users"].find_one({"_id": ObjectId(user_id)}, {"self_address": 1})
    record.self_address = (user_doc or {}).get("self_address")
    record.source = ledger.get("answer_source") if ledger else None


async def run_scenario(db: AsyncIOMotorDatabase, scenario: Scenario, *,
                       turn_fn: Optional[TurnFn] = None,
                       today: Optional[date] = None) -> ScenarioRun:
    turn_fn = turn_fn or run_turn
    today = today or to_local(now_utc()).date()
    user = await prepare(db, scenario, today)
    ctx = await check_context(db, today)
    run = ScenarioRun(scenario_id=scenario.id, today=today)
    user_id = str(user.id)

    thread_id = interrupt_id = proposal_id = None
    for turn in scenario.turns:
        if turn.say is not None:
            question: Any = turn.say
            action = turn.say
        else:
            action = f"[nút {turn.press}]"
            if interrupt_id is None:
                record = TurnRecord(action=action, error="không có đề xuất chờ để bấm nút")
                run.turns.append(TurnResult(record, check_turn(record, turn.expect, ctx)))
                continue
            question = ResumeAction(
                {"yes": "approve", "no": "reject", "change_time": "change_time"}[turn.press])

        record = TurnRecord(action=action)
        turn_id = None
        since = now_utc()
        since = since.replace(microsecond=since.microsecond // 1000 * 1000)  # Mongo lưu tới ms
        started = time.monotonic()
        try:
            async for event in turn_fn(db, user, question, client_message_id=uuid4().hex,
                                       thread_id=thread_id, interrupt_id=interrupt_id):
                if event.type == "tool_started":
                    record.tools.append(event.data.get("name", ""))
                elif event.type == "complete":
                    record.answer = event.data.get("answer") or ""
                    gate = event.data.get("interrupt") or {}
                    new_id = gate.get("id")
                    target = (gate.get("value") or {}).get("proposal_id")
                    record.renewed_interrupt = bool(
                        interrupt_id and new_id and interrupt_id != new_id
                        and proposal_id and proposal_id == target and thread_id == event.data["thread_id"])
                    thread_id, turn_id = event.data["thread_id"], event.data["turn_id"]
                    interrupt_id, proposal_id = new_id, target
                elif event.type == "error":
                    record.error = str(event.data.get("message") or event.data)
        except Exception as exc:          # một lượt hỏng không được làm hỏng cả lần chạy
            record.error = f"{type(exc).__name__}: {exc}"
        record.seconds = time.monotonic() - started
        await _snapshot(db, user_id, since, record, thread_id=thread_id, turn_id=turn_id)
        run.turns.append(TurnResult(record, check_turn(record, turn.expect, ctx)))
    return run
