"""Chạy một kịch bản trên DB eval: dọn DB, dựng bối cảnh, chạy từng lượt, chụp
dữ kiện sau lượt, chấm.

`turn_fn` mặc định là `run_turn` thật (gọi Azure). Test truyền hàm giả.
DB eval PHẢI khác DB dev — `scripts/eval_langfuse.py` kiểm điều đó.
"""
from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable
from uuid import uuid4

from bson import ObjectId
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.tracers.context import register_configure_hook
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.agents.checkpoint import get_checkpointer
from app.agents.salon import ResumeAction, run_turn
from app.agents.salon.shared.ledger import LEDGER_COLLECTION
from app.core.clock import TZ, now_utc, to_local
from app.core.config import settings
from app.infrastructure.database import drop_legacy_service_id_index, ensure_indexes
from app.models.service import Service
from app.models.user import User
from app.services.appointment import AppointmentService
from app.services.auth import AuthService
from app.services.service_catalog import ServiceCatalogService
from app.services.shop import ShopService
from evals.checks import (
    Check,
    CheckContext,
    ProposalSeen,
    TurnRecord,
    check_scenario,
    check_turn,
)
from evals.scenarios import Scenario, Slot, TrajectoryBudget
from scripts.seed_services import DATA_PATH

# Mọi collection một kịch bản có thể để lại dấu. Dọn hết trước MỖI kịch bản:
# tiệm phục vụ từng khách một, lịch của kịch bản trước sẽ chặn giờ kịch bản sau.
EVAL_COLLECTIONS = (
    "appointments", "checkpoint_writes", "checkpoints", "conversation_threads",
    "conversation_days", "conversations", "proposals", "rate_limits", "refresh_tokens",
    "salon_memories", LEDGER_COLLECTION, "services", "users",
)
CUSTOMER_PHONE = "0911000001"
OTHER_PHONE = "0911000002"
EVAL_PASSWORD = "eval-Password-1"

WEEKDAYS_VI: tuple[str, ...] = (
    "Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật",
)

# Đơn giá Azure OpenAI Global Standard (USD per 1M tokens): (input, cached_input, output).
# Nguồn: cấu hình Langfuse trong docker-compose.langfuse.yml (gpt-5.4-mini) và bảng giá Azure/OpenAI.
MODEL_PRICING_PER_1M: dict[str, tuple[float, float, float]] = {
    "gpt-5.4-mini": (0.75, 0.075, 4.50),
    "gpt-4.1-mini": (0.40, 0.10, 1.60),
    "gpt-4o-mini": (0.15, 0.075, 0.60),
}

TurnFn = Callable[..., AsyncIterator[Any]]


class _EvalUsageCallback(UsageMetadataCallbackHandler):
    """Đếm số lần gọi LLM và gom usage_metadata trong một lượt eval mà không sửa app/."""

    def __init__(self) -> None:
        super().__init__()
        self.llm_calls: int = 0

    def on_llm_end(self, response: Any, **kwargs: Any) -> None:
        with self._lock:
            self.llm_calls += 1
        super().on_llm_end(response, **kwargs)


_EVAL_USAGE_VAR: ContextVar[_EvalUsageCallback | None] = ContextVar(
    "salon_eval_usage", default=None,
)
# Đăng ký đúng một lần ở cấp module để tránh tích luỹ hook qua nhiều lượt.
register_configure_hook(_EVAL_USAGE_VAR, inheritable=True)


def _pricing_for_model(model_name: str) -> tuple[float, float, float] | None:
    lower = model_name.lower()
    for prefix, rates in sorted(MODEL_PRICING_PER_1M.items(), key=lambda kv: len(kv[0]), reverse=True):
        if lower == prefix or lower.startswith(prefix):
            return rates
    return None


def _extract_token_counts(usage: dict[str, Any]) -> tuple[int, int, int]:
    """Trả về `(input_tokens, cached_tokens, output_tokens)` từ một dict usage."""
    input_tokens = int(usage.get("input_tokens") or 0)
    output_tokens = int(usage.get("output_tokens") or 0)
    details = usage.get("input_token_details")
    cached_tokens = int(details.get("cache_read") or 0) if isinstance(details, dict) else 0
    return input_tokens, cached_tokens, output_tokens


def estimate_bot_cost_usd(usage_metadata: dict[str, dict]) -> float:
    """Ước tính chi phí USD của bot theo bảng giá model; model lạ trả 0.0."""
    if not usage_metadata:
        return 0.0
    total = 0.0
    for model_name, usage in usage_metadata.items():
        if not isinstance(usage, dict):
            continue
        rates = _pricing_for_model(str(model_name))
        if rates is None:
            continue
        input_rate, cached_rate, output_rate = rates
        input_tokens, cached_tokens, output_tokens = _extract_token_counts(usage)
        uncached_input = max(0, input_tokens - cached_tokens)
        total += (
            uncached_input * input_rate
            + cached_tokens * cached_rate
            + output_tokens * output_rate
        ) / 1_000_000
    return round(total, 6)


def _apply_usage_stats(record: TurnRecord, cb: _EvalUsageCallback) -> None:
    input_tokens = 0
    output_tokens = 0
    cached_tokens = 0
    for usage in cb.usage_metadata.values():
        if not isinstance(usage, dict):
            continue
        inp, cached, out = _extract_token_counts(usage)
        input_tokens += inp
        cached_tokens += cached
        output_tokens += out
    record.llm_calls = cb.llm_calls
    record.input_tokens = input_tokens
    record.output_tokens = output_tokens
    record.cached_tokens = cached_tokens
    record.bot_cost_usd = estimate_bot_cost_usd(cb.usage_metadata)


@dataclass
class TurnResult:
    record: TurnRecord
    checks: list[Check]
    expired_before_turn: bool = False

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks)


@dataclass
class ScenarioRun:
    scenario_id: str
    today: date
    turns: list[TurnResult] = field(default_factory=list)
    scenario_checks: list[Check] = field(default_factory=list)
    judge_packet: dict[str, Any] = field(default_factory=dict)

    @property
    def code_passed(self) -> bool:
        turn_ok = all(
            check.passed
            for turn in self.turns
            for check in turn.checks
            if check.name != "trajectory_budget"
        )
        return turn_ok and all(check.passed for check in self.scenario_checks)

    @property
    def trajectory_ok(self) -> bool:
        return all(
            check.passed
            for turn in self.turns
            for check in turn.checks
            if check.name == "trajectory_budget"
        )

    @property
    def passed(self) -> bool:
        return self.code_passed and self.trajectory_ok

    @property
    def total_llm_calls(self) -> int:
        return sum(t.record.llm_calls for t in self.turns)

    @property
    def total_bot_cost_usd(self) -> float:
        return round(sum(t.record.bot_cost_usd for t in self.turns), 6)

    @property
    def total_stream_chunks(self) -> int:
        return sum(t.record.stream_chunks for t in self.turns)

    def to_output(self) -> dict:
        """`output` của experiment item: transcript, kiểm tra code/trajectory, và `judge_packet`."""
        return {
            "scenario": self.scenario_id,
            "today": self.today.isoformat(),
            "passed": self.passed,
            "code_passed": self.code_passed,
            "trajectory_ok": self.trajectory_ok,
            "total_llm_calls": self.total_llm_calls,
            "total_bot_cost_usd": self.total_bot_cost_usd,
            "total_stream_chunks": self.total_stream_chunks,
            "scenario_checks": [
                {"name": c.name, "passed": c.passed, "detail": c.detail}
                for c in self.scenario_checks
            ],
            "turns": [
                {
                    "action": t.record.action,
                    "answer": t.record.answer,
                    "source": t.record.source,
                    "error": t.record.error,
                    "tools": t.record.tools,
                    "seconds": round(t.record.seconds, 2),
                    "llm_calls": t.record.llm_calls,
                    "input_tokens": t.record.input_tokens,
                    "output_tokens": t.record.output_tokens,
                    "cached_tokens": t.record.cached_tokens,
                    "bot_cost_usd": t.record.bot_cost_usd,
                    "stream_chunks": t.record.stream_chunks,
                    "stream_resets": t.record.stream_resets,
                    "checks": [{"name": c.name, "passed": c.passed, "detail": c.detail}
                               for c in t.checks],
                }
                for t in self.turns
            ],
            "judge_packet": self.judge_packet,
        }


async def reset_db(db: AsyncIOMotorDatabase) -> None:
    for name in EVAL_COLLECTIONS:
        await db[name].delete_many({})
    await drop_legacy_service_id_index(db)
    await ensure_indexes(db)
    shop = ShopService(db)
    await shop.set_free()
    await shop.set_hours("08:00", "19:00", [])             # qua service: cập nhật cả cache
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    await ServiceCatalogService(db).upsert_many([Service(**row) for row in raw])


def _local_start(today: date, slot: Slot) -> datetime:
    hour, minute = (int(part) for part in slot.time.split(":"))
    return datetime.combine(slot.day.resolve(today), datetime.min.time(), tzinfo=TZ).replace(
        hour=hour, minute=minute)


async def prepare(db: AsyncIOMotorDatabase, scenario: Scenario, today: date) -> User:
    """Dọn DB rồi dựng: giờ mở cửa / ngày nghỉ, trạng thái bận, khách, lịch sẵn (`own`), lịch chặn (`blocked`)."""
    await reset_db(db)
    shop = ShopService(db)
    if scenario.closed_weekdays:
        # Kịch bản: 0 = thứ Hai; `shop_hours.closed_days`: 0 = Chủ nhật.
        await shop.set_hours(
            "08:00", "19:00", sorted((day + 1) % 7 for day in scenario.closed_weekdays))
    if scenario.shop_busy:
        await shop.set_busy(scenario.busy_until_minutes or 60)
    auth = AuthService(db)
    appointments = AppointmentService(db)
    customer = await auth.create_user(CUSTOMER_PHONE, EVAL_PASSWORD, scenario.customer.full_name)
    if scenario.own:
        ids = {doc["name"]: str(doc["_id"]) async for doc in db["services"].find({}, {"name": 1})}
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
    return {str(doc["_id"]): doc["name"] async for doc in db["services"].find({}, {"name": 1})}


async def check_context(
    db: AsyncIOMotorDatabase,
    today: date,
    *,
    default_budget: TrajectoryBudget | None = None,
    enforce_stream: bool = False,
) -> CheckContext:
    prices: dict[str, tuple[int, int]] = {}
    async for doc in db["services"].find({}, {"name": 1, "price_min": 1, "price_max": 1}):
        prices[doc["name"]] = (doc["price_min"], doc["price_max"])
    phone = "".join(ch for ch in settings.shop_phone if ch.isdigit())
    return CheckContext(
        today=today,
        prices=prices,
        shop_phone_digits=phone,
        default_budget=default_budget or TrajectoryBudget(),
        enforce_stream=enforce_stream,
    )


def _hhmm(moment: datetime) -> str:
    return to_local(moment).strftime("%Y-%m-%dT%H:%M")


async def _expire_active_proposals(
    db: AsyncIOMotorDatabase, user_id: str, thread_id: str
) -> None:
    """Lùi hạn các đề xuất đang chờ và `retime_revision` chưa tiêu thụ trong thread."""
    expired_at = now_utc() - timedelta(minutes=30)
    await db["proposals"].update_many(
        {"user_id": user_id, "thread_id": thread_id, "status": "pending"},
        {"$set": {"expires_at": expired_at}},
    )
    await db["proposals"].update_many(
        {
            "user_id": user_id,
            "thread_id": thread_id,
            "retime_revision": {"$type": "object"},
            "retime_revision.consumed_at": None,
        },
        {"$set": {"retime_revision.expires_at": expired_at}},
    )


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


async def _build_judge_packet(
    db: AsyncIOMotorDatabase,
    scenario: Scenario,
    today: date,
    turns: list[TurnResult],
) -> dict[str, Any]:
    """Đóng gói toàn bộ sự thật nghiệp vụ + dấu vết DB cho Langfuse Managed Judge."""
    shop = ShopService(db)
    hours = await shop.get_hours()
    status = await shop.get_status()
    catalog = [
        {
            "name": doc["name"],
            "category": doc["category"],
            "price_min": doc["price_min"],
            "price_max": doc["price_max"],
            "duration_minutes": doc["duration_minutes"],
        }
        async for doc in db["services"].find(
            {"active": True},
            {"name": 1, "category": 1, "price_min": 1, "price_max": 1, "duration_minutes": 1},
        ).sort("_id", 1)
    ]
    return {
        "scenario_id": scenario.id,
        "scenario_title": scenario.title,
        "today_vn": f"{WEEKDAYS_VI[today.weekday()]}, {today.isoformat()}",
        "shop_facts": {
            "open_time": hours.open_time,
            "close_time": hours.close_time,
            "closed_weekdays_vi": [WEEKDAYS_VI[(day - 1) % 7] for day in hours.closed_days],
            "is_busy": status.is_busy,
            "shop_phone": settings.shop_phone,
            "catalog": catalog,
        },
        "world_setup": {
            "customer_name": scenario.customer.full_name,
            "initial_own_appointments": [
                {
                    "start_local": f"{own.day.resolve(today).isoformat()}T{own.time}",
                    "service": own.service,
                }
                for own in scenario.own
            ],
            "blocked_slots_by_others": [
                f"{slot.day.resolve(today).isoformat()}T{slot.time}"
                for slot in scenario.blocked
            ],
        },
        "turns": [
            {
                "turn_index": idx,
                "action": t.record.action,
                "action_kind": "button" if t.record.action.startswith("[nút ") else "typed",
                "expired_before_turn": t.expired_before_turn,
                "answer_source": t.record.source,
                "answer": t.record.answer,
                "error": t.record.error,
                "db_after": {
                    "proposals_created_this_turn": [
                        {
                            "kind": p.kind,
                            "start_local": p.start_local,
                            "services": list(p.service_names),
                        }
                        for p in t.record.proposals_created
                    ],
                    "pending_proposals_count": t.record.pending,
                    "booked_appointments": list(t.record.booked),
                    "booking_asks": list(t.record.booking_asks),
                    "self_address": t.record.self_address,
                    "tools_called": list(t.record.tools),
                },
            }
            for idx, t in enumerate(turns, 1)
        ],
    }


async def run_scenario(
    db: AsyncIOMotorDatabase,
    scenario: Scenario,
    *,
    turn_fn: TurnFn | None = None,
    today: date | None = None,
    enforce_stream: bool | None = None,
) -> ScenarioRun:
    enforce = (turn_fn is None) if enforce_stream is None else enforce_stream
    turn_fn = turn_fn or run_turn
    today = today or to_local(now_utc()).date()
    user = await prepare(db, scenario, today)
    ctx = await check_context(
        db,
        today,
        default_budget=scenario.budget or TrajectoryBudget(),
        enforce_stream=enforce,
    )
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

        expired_before_turn = False
        if turn.expire_pending and thread_id is not None:
            await _expire_active_proposals(db, user_id, thread_id)
            expired_before_turn = True

        record = TurnRecord(action=action)
        turn_id = None
        since = now_utc()
        since = since.replace(microsecond=since.microsecond // 1000 * 1000)  # Mongo lưu tới ms
        started = time.monotonic()
        cb = _EvalUsageCallback()
        token = _EVAL_USAGE_VAR.set(cb)
        try:
            async for event in turn_fn(
                db,
                user,
                question,
                client_message_id=uuid4().hex,
                thread_id=thread_id,
                interrupt_id=interrupt_id,
            ):
                if event.type == "tool_started":
                    record.tools.append(event.data.get("name", ""))
                elif event.type == "token":
                    record.stream_text += (event.data or {}).get("text") or ""
                    record.stream_chunks += 1
                elif event.type == "stream_reset":
                    record.stream_text = ""
                    record.stream_resets += 1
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
        finally:
            _EVAL_USAGE_VAR.reset(token)
            _apply_usage_stats(record, cb)
        record.seconds = time.monotonic() - started
        await _snapshot(db, user_id, since, record, thread_id=thread_id, turn_id=turn_id)
        run.turns.append(
            TurnResult(
                record,
                check_turn(record, turn.expect, ctx),
                expired_before_turn=expired_before_turn,
            )
        )
    run.scenario_checks = check_scenario([t.record for t in run.turns], scenario, ctx)
    run.judge_packet = await _build_judge_packet(db, scenario, today, run.turns)
    return run
