"""Bộ nhớ dài hạn về khách (spec §3.5) — ba mục cố định trong namespace
`("memories", user_id)` của store (`memory/store.py`): `preferences`, `notes`,
`last_visit`. Đọc mỗi lượt bởi `ContextMiddleware` (vào khối bối cảnh, dưới
nhãn `Customer memory`); ghi DUY NHẤT bởi `consolidate_memory` — Orchestrator
không có tool ghi memory, nên chữ khách không bao giờ vào thẳng store.

Không tìm kiếm ngữ nghĩa (không embedding/vector index — spec §3.5): mỗi
khách chỉ vài mục nhỏ, đọc cả ba khoá bằng `aget`, không `asearch`.

`memory/` KHÔNG import từ `orchestrator/` (dù `orchestrator/middleware`
import ngược lại từ `memory/`): `_is_summary`/`_is_final_reply` dưới đây lặp
lại hai điều kiện nhỏ của `orchestrator/middleware/turns.py` thay vì import,
để gói này không phụ thuộc Orchestrator.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime
from typing import Optional, Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.store.base import BaseStore
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel, Field

from app.agents.checkpoint import get_checkpointer
from app.agents.llm import build_chat_model
from app.agents.salon.memory.prompts import MEMORY_PROMPT
from app.agents.salon.shared.text_scan import (
    scan_money,
    scan_spoken_clocks,
    scan_times,
    words,
)
from app.agents.salon.shared.tool_names import CONTROL_TOOLS, SUBAGENT_TOOLS
from app.core.clock import to_local
from app.core.config import settings
from app.core.logging import get_logger
from app.core.text import single_line
from app.infrastructure.redis import cache_get_or_load, cache_refresh, distrust
from app.models.user import User

logger = get_logger(__name__)

MEMORY_NAMESPACE = "memories"

# L1: Redis, mỗi khách một khoá, TTL 30 phút (Global Constraints) — tên
# database lấy từ `settings.mongo_db_name` (đúng DB `make_store()` dùng),
# không phải `db.name` của tham số truyền vào (gói này không đọc Mongo trực
# tiếp, mọi thứ đi qua `store`).
MEMORY_CACHE_TTL_SECONDS = 1800

# Tiến trình ghi nền của `consolidate_memory` (mẫu `_INFLIGHT_APPROVALS` của
# `app/services/proposal.py`, `_INFLIGHT` của `app/agents/salon/turn/run.py`):
# lượt chat bị huỷ giữa lúc ghi vẫn để việc ghi ba khoá + làm mới cache chạy
# xong, không kẹt bộ nhớ cũ.
_INFLIGHT: set[asyncio.Future] = set()


def _safe_error_extra(exc: Exception) -> dict:
    """KHÔNG log `str(exc)` ở module này: thông điệp lỗi Mongo/pydantic có
    thể mang nguyên văn bản ghi đang đọc/ghi — chữ khách (sở thích, ghi chú,
    trích đoạn trò chuyện), vd `pymongo.errors.BulkWriteError` chép cả tài
    liệu lỗi vào message (review round 2, xác nhận bằng `MongoDBStore` thật).
    Chỉ giữ `error_type`; cộng `error_code` khi exception có `code` kiểu int
    (`OperationFailure`/`BulkWriteError` và họ hàng)."""
    extra: dict = {"error_type": type(exc).__name__}
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        extra["error_code"] = code
    return extra


# "Tóm tắt + 6 message khách/bot cuối" (task brief) — đủ cho model viết bộ
# nhớ mà không phải đọc lại cả cuộc trò chuyện trước.
_RECENT_MESSAGE_COUNT = 6
_SUMMARY_SOURCE = "summarization"

# Tên tool nội bộ — một dòng memory nhắc tới tên này gần như chắc chắn là
# model đang chép lại một lời gọi tool thay vì viết sự thật về khách. MỘT
# nguồn duy nhất (`shared/tool_names.py`), không chép tay — review round 1:
# một bản chép tay đã lạc hậu, thiếu `parse_time`.
# Historical transcripts may contain tools removed from the live registry.
_TOOL_NAMES = CONTROL_TOOLS | SUBAGENT_TOOLS | {"propose_appointment", "propose_cancel", "remember_next_request"}
_HEX_DIGITS = frozenset("0123456789abcdef")


class LastVisit(BaseModel):
    day: date
    lines: list[str] = Field(default_factory=list)


class CustomerMemory(BaseModel):
    preferences: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    last_visit: Optional[LastVisit] = None


# ---------------------------------------------------------------------------
# sanitize_memory — hàng rào trước khi ghi (spec §3.5)
# ---------------------------------------------------------------------------


def _looks_like_id(token: str) -> bool:
    """24 ký tự hex liền nhau — hình dạng `ObjectId` Mongo. So bằng `str`
    method (Global Constraints: không regex trong `app/agents/salon`): đúng
    độ dài và mọi ký tự nằm trong tập hex."""
    return len(token) == 24 and set(token.lower()) <= _HEX_DIGITS


def _is_safe(line: str) -> bool:
    """Một dòng memory không được mang giờ / tiền / id / tên tool — những
    thứ đó luôn đọc lại từ DB mỗi lượt, không bao giờ là sự thật đóng băng
    trong bộ nhớ dài hạn (spec §3.5)."""
    if scan_times(line) or scan_spoken_clocks(line) or scan_money(line):
        return False
    if any(name in line.lower() for name in _TOOL_NAMES):
        return False
    if any(_looks_like_id(token) for token in words(line)):
        return False
    return True


def _clean_lines(raw: Sequence[str], *, max_chars: int) -> list[str]:
    out: list[str] = []
    for item in raw:
        line = single_line(item, max_chars)
        if line is not None and _is_safe(line):
            out.append(line)
    return out


def _total_chars(*groups: Sequence[str]) -> int:
    return sum(len(item) for group in groups for item in group)


def sanitize_memory(memory: CustomerMemory, *, max_chars: int) -> CustomerMemory:
    """Hàng rào của bộ nhớ dài hạn (spec §3.5, task brief): bỏ mục mang giờ /
    tiền / id / tên tool, mỗi mục qua `single_line`, rồi cắt bớt MỤC CUỐI
    (lần lượt `last_visit`, `notes`, `preferences` — đúng thứ tự khai trong
    `CustomerMemory`, mục khai sau bị cắt trước) tới khi tổng ký tự của cả ba
    mục ≤ `max_chars`."""
    preferences = _clean_lines(memory.preferences, max_chars=max_chars)
    notes = _clean_lines(memory.notes, max_chars=max_chars)
    visit_lines = (
        _clean_lines(memory.last_visit.lines, max_chars=max_chars)
        if memory.last_visit is not None else []
    )

    while _total_chars(preferences, notes, visit_lines) > max_chars:
        if visit_lines:
            visit_lines.pop()
        elif notes:
            notes.pop()
        elif preferences:
            preferences.pop()
        else:
            break

    last_visit = (
        LastVisit(day=memory.last_visit.day, lines=visit_lines)
        if memory.last_visit is not None and visit_lines else None
    )
    return CustomerMemory(preferences=preferences, notes=notes, last_visit=last_visit)


# ---------------------------------------------------------------------------
# read_memory / read_memory_cached / render_memory
# ---------------------------------------------------------------------------


def memory_cache_key(user_id: str) -> str:
    return f"memory:{settings.mongo_db_name}:{user_id}"


async def _load_memory(store: BaseStore, user_id: str) -> CustomerMemory:
    """Đọc ba mục cố định của namespace `("memories", user_id)` — khách mới,
    chưa từng được gom, trả về bộ nhớ rỗng. KHÔNG fail-soft: mọi lỗi đọc/parse
    ném ra ngoài, để nơi gọi (`read_memory`, `read_memory_cached`) tự quyết có
    nuốt lỗi hay không — `ContextMiddleware` cần phân biệt "lỗi đọc store" với
    "khách chưa có gì" để không nhớ nhầm bộ nhớ rỗng 30 phút ở Redis.

    `refresh_ttl=False`: mặc định của `MongoDBStore` là ghi lại `updated_at`
    ở MỖI lần đọc — review focus Task 4 (đọc không được ghi Mongo)."""
    namespace = (MEMORY_NAMESPACE, user_id)
    preferences_item = await store.aget(namespace, "preferences", refresh_ttl=False)
    notes_item = await store.aget(namespace, "notes", refresh_ttl=False)
    last_visit_item = await store.aget(namespace, "last_visit", refresh_ttl=False)

    last_visit: Optional[LastVisit] = None
    if last_visit_item is not None:
        data = last_visit_item.value.get("data") or {}
        if data.get("day") and data.get("lines"):
            last_visit = LastVisit(day=data["day"], lines=list(data["lines"]))

    return CustomerMemory(
        preferences=list((preferences_item.value.get("data") if preferences_item else None) or []),
        notes=list((notes_item.value.get("data") if notes_item else None) or []),
        last_visit=last_visit,
    )


async def read_memory(store: BaseStore, user_id: str) -> CustomerMemory:
    """Đọc thẳng Mongo qua `store`, không qua Redis — bước gom trí nhớ dùng
    hàm này (Global Constraints: đường gom không đi qua bản nhớ).

    FAIL-SOFT (review round 1, controller re-chấm): một bản ghi hỏng (vd
    `last_visit.day` không parse được thành `date`) không được làm hỏng cả
    lượt của khách đó — mọi lỗi đọc/parse chỉ log `memory_read_failed` và trả
    bộ nhớ rỗng, để `ContextMiddleware` vẫn dựng được khối bối cảnh."""
    try:
        return await _load_memory(store, user_id)
    except Exception as exc:
        logger.warning("memory_read_failed", extra={"user_id": user_id, **_safe_error_extra(exc)})
        return CustomerMemory()


async def read_memory_cached(
    store: BaseStore, user_id: str, *, raise_on_error: bool = False,
) -> CustomerMemory:
    """`read_memory` qua Redis (L1, 30 phút, một khoá mỗi khách). Cache hỏng
    hoặc theo cấu trúc cũ (`model_validate_json` ném lỗi) đọc lại store ngay
    trong `cache_get_or_load` (`decode` nằm trong khối `try` của hàm đó).

    `raise_on_error=True`: cho `ContextMiddleware` bọc qua `holder.memory_once`
    — lỗi đọc store (Mongo lỗi) phải NÉM ra ngoài để vòng gọi đó dùng bối cảnh
    rỗng mà KHÔNG đánh dấu đã nạp, thay vì nuốt lỗi rồi để `memory_once` nhớ
    nhầm "khách chưa có gì" suốt phần còn lại của lượt. Mặc định (`False`,
    dùng ở nơi khác nếu có) giữ cách xử lý lỗi fail-soft như `read_memory`."""
    key = memory_cache_key(user_id)

    async def _loader() -> CustomerMemory:
        return await _load_memory(store, user_id)

    try:
        return await cache_get_or_load(
            key,
            MEMORY_CACHE_TTL_SECONDS,
            _loader,
            encode=lambda memory: memory.model_dump_json(),
            decode=lambda raw: CustomerMemory.model_validate_json(raw),
        )
    except Exception as exc:
        if raise_on_error:
            raise
        logger.warning("memory_read_failed", extra={"user_id": user_id, **_safe_error_extra(exc)})
        return CustomerMemory()


def render_memory(memory: CustomerMemory) -> Optional[str]:
    """Chữ bộ nhớ dài hạn cho khối bối cảnh (`shared/context.py::render_context`,
    nhãn `Customer memory`) — `None` khi khách chưa có gì, để khối bối cảnh bỏ
    hẳn dòng đó thay vì in một nhãn rỗng."""
    if not memory.preferences and not memory.notes and memory.last_visit is None:
        return None
    parts: list[str] = []
    if memory.preferences:
        parts.append("Preferences: " + "; ".join(memory.preferences))
    if memory.notes:
        parts.append("Notes: " + "; ".join(memory.notes))
    if memory.last_visit is not None:
        parts.append(
            f"Last visit ({memory.last_visit.day.isoformat()}): "
            + "; ".join(memory.last_visit.lines)
        )
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# consolidate_memory — bước gom (spec §3.5)
# ---------------------------------------------------------------------------


def _is_summary(message: BaseMessage) -> bool:
    return (isinstance(message, HumanMessage)
            and message.additional_kwargs.get("lc_source") == _SUMMARY_SOURCE)


def _is_final_reply(message: BaseMessage) -> bool:
    return isinstance(message, AIMessage) and not (message.tool_calls or message.invalid_tool_calls)


def _relevant_messages(messages: Sequence[BaseMessage]) -> list[BaseMessage]:
    """Bản tóm tắt (nếu có) + `_RECENT_MESSAGE_COUNT` message khách/bot cuối.
    Bỏ ToolMessage và AIMessage có tool call: chúng mang id/giờ thô của một
    lần gọi tool, đúng thứ `consolidate_memory` không bao giờ được chép lại
    làm sự thật của bộ nhớ dài hạn."""
    summary = next((m for m in messages if _is_summary(m)), None)
    talk = [m for m in messages
            if (isinstance(m, HumanMessage) and not _is_summary(m)) or _is_final_reply(m)]
    recent = talk[-_RECENT_MESSAGE_COUNT:]
    return ([summary] if summary is not None else []) + recent


def _transcript(messages: Sequence[BaseMessage]) -> str:
    lines: list[str] = []
    for message in messages:
        if _is_summary(message):
            lines.append(f"summary: {single_line(message.text, 1200) or ''}")
        else:
            role = "customer" if isinstance(message, HumanMessage) else "salon"
            lines.append(f"{role}: {single_line(message.text, 400) or ''}")
    return "\n".join(lines)


def _format_group(items: Sequence[str]) -> str:
    return "; ".join(items) or "(none)"


async def _write_and_refresh(
    store: BaseStore, user_id: str, namespace: tuple[str, str],
    cleaned: CustomerMemory, now: datetime,
) -> None:
    """Ba `aput` rồi làm mới cache Redis (L1) bằng `cache_refresh` (đọc LẠI
    Mongo tại đúng lúc ghi Redis, tránh lỗ hổng thứ tự khi hai lượt gom chồng
    nhau — xem docstring `cache_refresh`; nó tự log lỗi loader/ghi và để khoá
    hết được tin khi hỏng, nên không cần bọc thêm `try/except` ở đây). Chạy
    thành task riêng (`_INFLIGHT`), huỷ `consolidate_memory` giữa chừng không
    dừng được luồng này (`asyncio.shield`). `finally` PHẢI nằm trong coroutine
    này: đặt ở `consolidate_memory` thì khi bị huỷ, `finally` ở đó cũng bị
    huỷ theo.

    Lỗi `aput` thường (giữa ba lần ghi) vẫn ném ra ngoài sau `finally` — nơi
    gọi (`consolidate_memory`) bắt và trả `False`; `finally` vẫn thử
    `cache_refresh` để cache khớp với Mongo (dù chỉ ghi được một phần). Bị
    HUỶ ngay giữa một `aput` (vd tắt tiến trình) thì khác: không gì đảm bảo
    còn được lịch để `await` tiếp, nên chỉ `distrust(key)` (đồng bộ, không
    `await`) rồi ném lại — bỏ qua `cache_refresh` thay vì có thể treo."""
    key = memory_cache_key(user_id)
    cancelled = False
    try:
        await store.aput(namespace, "preferences",
                         {"data": cleaned.preferences, "updated_at": now.isoformat()})
        await store.aput(namespace, "notes",
                         {"data": cleaned.notes, "updated_at": now.isoformat()})
        if cleaned.last_visit is not None:
            await store.aput(namespace, "last_visit", {
                "data": {"day": cleaned.last_visit.day.isoformat(), "lines": cleaned.last_visit.lines},
                "updated_at": now.isoformat(),
            })
    except asyncio.CancelledError:
        cancelled = True
        distrust(key)
        raise
    finally:
        if not cancelled:
            await cache_refresh(
                key, MEMORY_CACHE_TTL_SECONDS,
                lambda: _load_memory(store, user_id),
                encode=lambda memory: memory.model_dump_json(),
            )


async def _run_shielded_write(
    store: BaseStore, user_id: str, namespace: tuple[str, str],
    cleaned: CustomerMemory, now: datetime, log_extra: dict,
) -> None:
    """Chạy `_write_and_refresh` thành task trong `_INFLIGHT`, chờ qua
    `asyncio.shield` — hết giờ (bộ bọc `wait_for` của `turn/run.py`, canceller
    thật ở production; lượt mới thay đã được `turn/run.py` tự shield khỏi đó
    rồi) chỉ dừng việc CHỜ ở đây, không dừng `_write_and_refresh`.

    Bị huỷ: không còn ai `await` lại `task` để lấy lỗi ghi (nếu có) — `asyncio`
    tự in "Task exception was never retrieved", log của mình thì không có gì.
    Thêm `_log_dropped_failure` làm done-callback NGAY LÚC bị huỷ (không phải
    lúc tạo `task`): `task` xong trước hay sau thời điểm này đều không quan
    trọng — một callback thêm vào task ĐÃ xong vẫn tự chạy đúng một lần."""
    task = asyncio.ensure_future(_write_and_refresh(store, user_id, namespace, cleaned, now))
    _INFLIGHT.add(task)
    task.add_done_callback(_INFLIGHT.discard)

    def _log_dropped_failure(done_task: asyncio.Future) -> None:
        if done_task.cancelled():
            return
        exc = done_task.exception()
        if exc is not None:
            logger.warning("memory_consolidate_failed", extra={**log_extra, **_safe_error_extra(exc)})

    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        task.add_done_callback(_log_dropped_failure)
        raise


async def consolidate_memory(
    db: AsyncIOMotorDatabase, store: BaseStore, user: User, *,
    previous_thread_id: str, now: datetime, turn_id: Optional[str] = None,
) -> bool:
    """Bước gom bộ nhớ dài hạn (spec §3.5): chạy ở lượt ĐẦU TIÊN của một cuộc
    trò chuyện MỚI, TRƯỚC khi Orchestrator chạy, trên thread CŨ vừa đóng lại
    (`ConversationThread.previous_id`). `db` không được đọc trực tiếp ở đây —
    mọi thứ cần đều tới từ checkpoint của thread cũ và store — tham số giữ lại
    để chữ ký đồng dạng với các bước đầu lượt khác của gói, phòng khi một bản
    sau cần tra thêm sự thật nghiệp vụ. `turn_id` (lượt ĐANG chạy, gọi bước
    gom này — không phải lượt của thread cũ) chỉ vào log, cho đúng bộ ba
    `user_id`/`turn_id`/`thread_id` mọi log có cấu trúc của gói phải mang.

    Không bao giờ ném: mọi lỗi (model lỗi, quá timeout, schema sai, VÀ lỗi
    lúc ghi ba khoá — review round 1: giai đoạn ghi từng nằm NGOÀI try) chỉ
    log `memory_consolidate_failed` và trả `False` — lượt hiện tại vẫn chạy
    với bộ nhớ cũ.

    Giới hạn đã biết: checkpoint có TTL `checkpoint_ttl_days` (mặc định 7
    ngày, `app/agents/checkpoint.py`). Một cuộc trò chuyện trước cách đây hơn
    ngần ấy ngày không còn checkpoint để đọc — `aget_tuple` trả `None`, hàm
    này trả `False` mà không log lỗi (biết trước, không phải sự cố), và
    `last_visit` giữ nguyên bản ghi cũ (chấp nhận, spec §3.5).
    """
    user_id = str(user.id)
    log_extra = {"user_id": user_id, "turn_id": turn_id, "thread_id": previous_thread_id}
    try:
        tuple_ = await get_checkpointer().aget_tuple(
            {"configurable": {"thread_id": previous_thread_id}})
        if tuple_ is None:
            return False
        messages = tuple_.checkpoint.get("channel_values", {}).get("messages", [])
        relevant = _relevant_messages(messages)
        if not relevant:
            return False

        previous = await read_memory(store, user_id)
        ts = tuple_.checkpoint.get("ts")
        conversation_day = to_local(datetime.fromisoformat(ts)).date() if ts else to_local(now).date()
        prompt = MEMORY_PROMPT.format(
            today=to_local(now).date().isoformat(),
            conversation_day=conversation_day.isoformat(),
            preferences=_format_group(previous.preferences),
            notes=_format_group(previous.notes),
            last_visit=(
                f"{previous.last_visit.day.isoformat()}: {_format_group(previous.last_visit.lines)}"
                if previous.last_visit is not None else "(none)"
            ),
            messages=_transcript(relevant),
        )
        model = build_chat_model(tags=["memory"], streaming=False)
        result = await asyncio.wait_for(
            model.with_structured_output(CustomerMemory).ainvoke(prompt),
            timeout=settings.salon_memory_timeout_seconds,
        )

        cleaned = sanitize_memory(result, max_chars=settings.salon_memory_max_chars)
        namespace = (MEMORY_NAMESPACE, user_id)
        await _run_shielded_write(store, user_id, namespace, cleaned, now, log_extra)
    except Exception as exc:
        logger.warning("memory_consolidate_failed", extra={**log_extra, **_safe_error_extra(exc)})
        return False
    return True
