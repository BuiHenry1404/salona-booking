"""TDD cho Task 4 (bản nhớ trí nhớ dài hạn, L0 trong lượt + L1 Redis).

`InMemoryStore` bọc đếm `aget` để kiểm "đọc một lần cho cả lượt" — không
dùng Mongo thật ở phần đọc (phần ghi/consolidate đã có `test_long_term.py`);
một test riêng (`test_reading_memory_does_not_write_mongo`) dùng
`MongoDBStore` thật trên `test_db` như `tests/salon/turn/test_native_booking_flows.py`.
"""
from __future__ import annotations

import asyncio
import contextlib
import gc
import uuid
from types import SimpleNamespace
from typing import Annotated, Any, TypedDict

import pytest
import structlog.testing
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore

from app.agents.salon.memory import long_term as long_term_module
from app.agents.salon.memory.long_term import (
    MEMORY_CACHE_TTL_SECONDS,
    MEMORY_NAMESPACE,
    CustomerMemory,
    consolidate_memory,
    memory_cache_key,
    read_memory,
    read_memory_cached,
)
from app.agents.salon.orchestrator.middleware import context as context_module
from app.agents.salon.orchestrator.state import SalonContext
from app.agents.salon.shared.context import SnapshotHolder
from app.core.clock import now_utc
from app.core.config import settings
from app.models.user import User
from tests.fakes import scripted
from tests.salon.subagents import a_user, default_hours

THREAD_ID = "thread-memory-cache"


def _user(phone: str) -> User:
    return User(phone=phone, hashed_password="x", full_name="Nguyễn Thị Lan")


class _S(TypedDict):
    messages: Annotated[list, add_messages]


async def _seed_thread(memory_checkpointer, thread_id: str, messages: list) -> None:
    """Dựng checkpoint đơn giản cho `thread_id` (như `tests/salon/memory/test_long_term.py`)."""
    graph = StateGraph(_S)
    graph.add_node("n", lambda s: {})
    graph.add_edge(START, "n")
    graph.add_edge("n", END)
    compiled = graph.compile(checkpointer=memory_checkpointer)
    await compiled.ainvoke({"messages": messages}, {"configurable": {"thread_id": thread_id}})


@contextlib.contextmanager
def _capture_unretrieved_task_warnings():
    """`asyncio` tự gọi `loop.call_exception_handler` với message chứa "was
    never retrieved" khi một `Task` giữ lỗi chưa ai lấy ra bị dọn rác — bắt
    lại message đó (không phải chỉ suy luận từ code) để chứng minh
    `_log_dropped_failure` thật sự lấy lỗi ra, không chỉ log rồi vẫn để
    `asyncio` phàn nàn thêm lần nữa."""
    loop = asyncio.get_event_loop()
    messages: list[str] = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda loop, context: messages.append(context.get("message", "")))
    try:
        yield messages
    finally:
        loop.set_exception_handler(previous)


class _CountingStore:
    """Bọc `BaseStore` thật, đếm số lần `aget` được gọi."""

    def __init__(self, inner: BaseStore) -> None:
        self._inner = inner
        self.aget_calls = 0

    async def aget(self, namespace, key, **kwargs):
        self.aget_calls += 1
        return await self._inner.aget(namespace, key, **kwargs)

    async def aput(self, namespace, key, value, **kwargs):
        return await self._inner.aput(namespace, key, value, **kwargs)


class _FailingThenAliveStore:
    """`aget` ném lỗi khi `fail=True`, đi thẳng tới store thật khi `fail=False`."""

    def __init__(self, inner: BaseStore) -> None:
        self._inner = inner
        self.fail = False

    async def aget(self, namespace, key, **kwargs):
        if self.fail:
            raise RuntimeError("mongo lỗi")
        return await self._inner.aget(namespace, key, **kwargs)

    async def aput(self, namespace, key, value, **kwargs):
        return await self._inner.aput(namespace, key, value, **kwargs)


class _StallingPutStore:
    """`aput` đứng chờ một `asyncio.Event` rồi mới ghi — mô phỏng ghi chậm bị
    huỷ giữa chừng (`test_timeout_during_write_still_caches_the_final_memory`)."""

    def __init__(self, inner: BaseStore, gate: asyncio.Event) -> None:
        self._inner = inner
        self._gate = gate

    async def aget(self, namespace, key, **kwargs):
        return await self._inner.aget(namespace, key, **kwargs)

    async def aput(self, namespace, key, value, **kwargs):
        await self._gate.wait()
        return await self._inner.aput(namespace, key, value, **kwargs)


async def _seed(store: BaseStore, user_id: str, *, preferences: list[str]) -> None:
    namespace = (MEMORY_NAMESPACE, user_id)
    await store.aput(namespace, "preferences", {"data": preferences, "updated_at": "2026-01-01T00:00:00+00:00"})


# ---------------------------------------------------------------------------
# read_memory_cached — L1 Redis
# ---------------------------------------------------------------------------


async def test_nine_model_calls_read_the_store_once(fake_redis):
    inner = InMemoryStore()
    user_id = f"khach-{uuid.uuid4().hex}"
    await _seed(inner, user_id, preferences=["thích làm nail"])
    store = _CountingStore(inner)

    for _ in range(9):
        memory = await read_memory_cached(store, user_id)
        assert memory.preferences == ["thích làm nail"]

    assert store.aget_calls == 3
    key = memory_cache_key(user_id)
    matching = [call for call in fake_redis.set_calls if call[0] == key]
    assert len(matching) == 1
    assert matching[0][2] == MEMORY_CACHE_TTL_SECONDS


async def test_store_failure_is_not_cached(fake_redis):
    inner = InMemoryStore()
    user_id = f"khach-{uuid.uuid4().hex}"
    store = _FailingThenAliveStore(inner)
    store.fail = True

    memory = await read_memory_cached(store, user_id)
    assert memory == CustomerMemory()
    assert fake_redis.store.get(memory_cache_key(user_id)) is None

    await _seed(inner, user_id, preferences=["thích làm nail"])
    store.fail = False
    memory = await read_memory_cached(store, user_id)
    assert memory.preferences == ["thích làm nail"]


async def test_bad_cached_memory_reads_the_store(fake_redis):
    inner = InMemoryStore()
    user_id = f"khach-{uuid.uuid4().hex}"
    await _seed(inner, user_id, preferences=["thích làm nail"])
    fake_redis.store[memory_cache_key(user_id)] = "{hỏng"

    memory = await read_memory_cached(inner, user_id)
    assert memory.preferences == ["thích làm nail"]


async def test_customers_never_share_memory(fake_redis):
    inner = InMemoryStore()
    a_id, b_id = f"khach-a-{uuid.uuid4().hex}", f"khach-b-{uuid.uuid4().hex}"
    await _seed(inner, a_id, preferences=["thích sơn gel"])
    await _seed(inner, b_id, preferences=["thích nhuộm tóc"])

    for _ in range(3):
        a = await read_memory_cached(inner, a_id)
        b = await read_memory_cached(inner, b_id)
        assert a.preferences == ["thích sơn gel"]
        assert b.preferences == ["thích nhuộm tóc"]


async def test_consolidation_replaces_the_cached_memory(test_db, memory_checkpointer, fake_redis, monkeypatch):
    """Lái qua `consolidate_memory` thật (checkpoint gieo sẵn + model giả),
    không gọi thẳng `_write_and_refresh` — đúng con đường sản xuất dùng."""
    user = _user("0901234580")
    user_id = str(user.id)
    namespace = (MEMORY_NAMESPACE, user_id)
    store = InMemoryStore()
    await store.aput(namespace, "preferences", {"data": ["cũ"], "updated_at": "2026-01-01T00:00:00+00:00"})
    await store.aput(namespace, "last_visit", {
        "data": {"day": "2026-01-01", "lines": ["lần trước cắt tóc"]},
        "updated_at": "2026-01-01T00:00:00+00:00",
    })
    warmed = await read_memory_cached(store, user_id)
    assert warmed.preferences == ["cũ"]

    thread_id = f"thread-{uuid.uuid4().hex}"
    await _seed_thread(memory_checkpointer, thread_id, [
        HumanMessage("chị đổi ý, giờ thích món khác"),
        AIMessage("Dạ, anh chị muốn đặt lúc mấy giờ ạ?"),
    ])
    model = scripted([CustomerMemory(preferences=["mới"], last_visit=None)], tags=("memory",))
    monkeypatch.setattr(long_term_module, "build_chat_model", lambda **kwargs: model)

    ok = await consolidate_memory(
        test_db, store, user, previous_thread_id=thread_id, now=now_utc(),
    )
    assert ok is True

    again = await read_memory_cached(store, user_id)
    assert again.preferences == ["mới"]
    assert again.last_visit is not None and again.last_visit.lines == ["lần trước cắt tóc"]


async def test_partial_consolidation_drops_old_cache(test_db, memory_checkpointer, fake_redis, monkeypatch):
    user = _user("0901234581")
    user_id = str(user.id)
    inner = InMemoryStore()
    await read_memory_cached(inner, user_id)  # warm an empty entry

    class _FailOnSecondPut:
        def __init__(self, inner):
            self._inner = inner
            self._puts = 0

        async def aget(self, namespace, key, **kwargs):
            return await self._inner.aget(namespace, key, **kwargs)

        async def aput(self, namespace, key, value, **kwargs):
            self._puts += 1
            if self._puts == 2:
                raise RuntimeError("mongo lỗi lúc ghi mục thứ hai")
            return await self._inner.aput(namespace, key, value, **kwargs)

    flaky = _FailOnSecondPut(inner)
    thread_id = f"thread-{uuid.uuid4().hex}"
    await _seed_thread(memory_checkpointer, thread_id, [
        HumanMessage("chị muốn làm nail"),
        AIMessage("Dạ, anh chị muốn ngày nào ạ?"),
    ])
    model = scripted([CustomerMemory(preferences=["mới"], notes=["ghi chú"])], tags=("memory",))
    monkeypatch.setattr(long_term_module, "build_chat_model", lambda **kwargs: model)

    ok = await consolidate_memory(
        test_db, flaky, user, previous_thread_id=thread_id, now=now_utc(),
    )
    assert ok is False

    actual = await read_memory(inner, user_id)
    cached = await read_memory_cached(inner, user_id)
    assert cached.preferences == actual.preferences
    assert cached.notes == actual.notes


async def test_overlapping_consolidations_never_leave_the_older_memory(fake_redis, monkeypatch):
    """Hai lượt gom chồng nhau cho MỘT khách (Task 4b, `cache_refresh` của
    Task 3). Lượt 1 ghi Mongo "cũ" xong, NHƯNG bị chặn ngay trước khi gọi
    `cache_refresh` (mô phỏng "lệnh SET của nó tới sau cùng": bước làm mới
    cache của nó — đọc lại Mongo RỒI ghi Redis — chỉ thật sự chạy SAU KHI lượt
    2 đã xong hẳn). Lượt 2 ghi Mongo "mới" và tự làm mới cache TRỌN VẸN trong
    lúc lượt 1 còn bị chặn. Mở chặn: lượt 1 giờ mới gọi `cache_refresh`.

    `cache_refresh` lấy số hiệu của khoá (`_begin_write`) NGAY LÚC ĐƯỢC GỌI,
    rồi mới đọc lại Mongo — nên dù bị hoãn cỡ nào, khi lượt 1 cuối cùng cũng
    chạy, nó tự đọc lại Mongo NGAY LÚC ĐÓ và thấy "mới" (lượt 2 đã ghi xong từ
    trước), không phải bản "cũ" nó từng thấy khi TỰ TÍNH giá trị sớm. Version
    của nó (sau lượt 2) cũng là version MỚI NHẤT nên được xác nhận — nhưng
    xác nhận đúng giá trị "mới", không phải "cũ".

    Lỗ hổng mà `cache_refresh` vá: nếu nơi gọi tự đọc Mongo SỚM (trước khi bị
    hoãn) rồi mới gọi `cache_set` với giá trị đã tính sẵn đó (cách cũ,
    `_write_and_refresh` trước Task 4b) thì giá trị bị hoãn tới sau cùng vẫn
    là "cũ" — và vì `_begin_write` của nó cũng đến sau cùng (không ai bắt đầu
    ghi sau nó), nó vẫn được xác nhận, đè "cũ" lên "mới". Xác nhận bằng
    mutation test trong báo cáo (đổi `_write_and_refresh` về đọc sớm + gọi
    `cache_set`, chặn đúng chỗ tương đương): bài đó FAIL, bài này PASS."""
    inner = InMemoryStore()
    user_id = f"khach-{uuid.uuid4().hex}"
    namespace = (MEMORY_NAMESPACE, user_id)

    gate = asyncio.Event()
    reached_refresh = asyncio.Event()
    original_cache_refresh = long_term_module.cache_refresh
    seen = False

    async def _gated_cache_refresh(key, ttl_s, loader, *, encode):
        nonlocal seen
        if not seen:
            seen = True
            reached_refresh.set()
            await gate.wait()
        return await original_cache_refresh(key, ttl_s, loader, encode=encode)

    monkeypatch.setattr(long_term_module, "cache_refresh", _gated_cache_refresh)

    first = asyncio.ensure_future(long_term_module._write_and_refresh(
        inner, user_id, namespace, CustomerMemory(preferences=["cũ"]), now_utc(),
    ))
    # Lượt 1 đã ghi xong Mongo "cũ", sắp gọi `cache_refresh` thì bị chặn.
    await reached_refresh.wait()

    # Lượt 2 chạy XONG HẲN (ghi Mongo "mới" + tự làm mới cache) trong khi
    # lượt 1 còn bị chặn.
    await long_term_module._write_and_refresh(
        inner, user_id, namespace, CustomerMemory(preferences=["mới"]), now_utc(),
    )

    # Mở chặn: lượt 1 giờ mới thật sự gọi `cache_refresh` — nó tự đọc lại
    # Mongo NGAY LÚC NÀY, sau khi lượt 2 đã ghi xong.
    gate.set()
    await first

    cached = await read_memory_cached(inner, user_id)
    assert cached.preferences == ["mới"]


async def test_refresh_read_failure_leaves_the_key_untrusted(
        test_db, memory_checkpointer, fake_redis, monkeypatch):
    """Ba `aput` ghi Mongo THÀNH CÔNG, nhưng bước đọc lại (trong `finally`,
    để làm mới cache) lỗi — `cache_refresh` tự log (`key`, `error_type`) và
    để khoá hết được tin, không ném ra ngoài. `consolidate_memory` vẫn trả
    `True` (phần ghi Mongo, việc chính, đã xong xuôi); lần đọc kế tiếp bỏ
    Redis, lấy đúng bản MỚI từ Mongo."""
    user = _user("0901234621")
    user_id = str(user.id)
    inner = InMemoryStore()

    class _FailOnReloadStore:
        def __init__(self, inner):
            self._inner = inner
            self._aget_calls = 0

        async def aget(self, namespace, key, **kwargs):
            self._aget_calls += 1
            # 3 lần đầu: `read_memory` ở đầu `consolidate_memory` đọc bản cũ.
            # Từ lần thứ 4: bước đọc lại để làm mới cache (trong `finally`).
            if self._aget_calls > 3:
                raise RuntimeError("mongo lỗi lúc đọc lại để làm mới cache")
            return await self._inner.aget(namespace, key, **kwargs)

        async def aput(self, namespace, key, value, **kwargs):
            return await self._inner.aput(namespace, key, value, **kwargs)

    failing = _FailOnReloadStore(inner)
    thread_id = f"thread-{uuid.uuid4().hex}"
    await _seed_thread(memory_checkpointer, thread_id, [
        HumanMessage("chị muốn làm nail"),
        AIMessage("Dạ, anh chị muốn ngày nào ạ?"),
    ])
    model = scripted([CustomerMemory(preferences=["mới"])], tags=("memory",))
    monkeypatch.setattr(long_term_module, "build_chat_model", lambda **kwargs: model)

    ok = await consolidate_memory(
        test_db, failing, user, previous_thread_id=thread_id, now=now_utc(),
    )
    assert ok is True

    again = await read_memory_cached(inner, user_id)
    assert again.preferences == ["mới"]


async def test_cancelled_mid_write_distrusts_a_previously_confirmed_key(fake_redis):
    """Lượt gom TRƯỚC đã ghi + xác nhận cache thành công. Lượt gom SAU bị
    HUỶ ngay giữa lần `aput` thứ hai (vd tắt tiến trình) — Mongo kết thúc ở
    trạng thái MỘT PHẦN: mục đầu đã đổi, mục sau vẫn giữ bản của lượt trước
    (lần `aput` đó không bao giờ chạy). Không `distrust(key)`, bản cache CŨ
    (của lượt trước, đã xác nhận THẬT) vẫn còn nguyên trong Redis và VẪN
    ĐƯỢC TIN — sai, vì Mongo đã đổi mục đầu. `distrust(key)` (đồng bộ, gọi
    trong nhánh `except asyncio.CancelledError` của `_write_and_refresh`)
    khiến lần đọc kế tiếp bỏ qua Redis, lấy đúng trạng thái MỘT PHẦN thật từ
    Mongo."""
    inner = InMemoryStore()
    user_id = f"khach-{uuid.uuid4().hex}"
    namespace = (MEMORY_NAMESPACE, user_id)

    # Lượt 1: ghi + xác nhận cache thành công.
    await long_term_module._write_and_refresh(
        inner, user_id, namespace,
        CustomerMemory(preferences=["cũ"], notes=["ghi chú cũ"]), now_utc(),
    )
    warmed = await read_memory_cached(inner, user_id)
    assert warmed.preferences == ["cũ"] and warmed.notes == ["ghi chú cũ"]

    # Lượt 2: huỷ NGAY GIỮA lần `aput` thứ hai ("notes") — lần `aput` đó
    # không bao giờ tới được `inner`.
    gate = asyncio.Event()

    class _StallOnSecondPut:
        def __init__(self, inner):
            self._inner = inner
            self._puts = 0

        async def aget(self, namespace, key, **kwargs):
            return await self._inner.aget(namespace, key, **kwargs)

        async def aput(self, namespace, key, value, **kwargs):
            self._puts += 1
            if self._puts == 2:
                await gate.wait()
            return await self._inner.aput(namespace, key, value, **kwargs)

    stalling = _StallOnSecondPut(inner)
    task = asyncio.ensure_future(long_term_module._write_and_refresh(
        stalling, user_id, namespace,
        CustomerMemory(preferences=["mới"], notes=["ghi chú mới"]), now_utc(),
    ))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # Mongo giờ MỘT PHẦN: preferences đã đổi, notes vẫn của lượt 1.
    actual = await read_memory(inner, user_id)
    assert actual.preferences == ["mới"]
    assert actual.notes == ["ghi chú cũ"]

    cached = await read_memory_cached(inner, user_id)
    assert cached.preferences == actual.preferences
    assert cached.notes == actual.notes


async def test_timeout_during_write_still_caches_the_final_memory(
        test_db, memory_checkpointer, fake_redis, monkeypatch):
    """Huỷ `consolidate_memory` ĐÚNG lúc `aput` đứng chờ `gate`, thả `gate`,
    chờ `_INFLIGHT` rỗng, rồi so bản nhớ Ở CACHE với bản MỚI mong đợi — so
    cache với store thôi không đủ (thiếu `asyncio.shield` thì cả hai vẫn giữ
    bản CŨ, test vẫn qua nếu chỉ so sánh hai thứ đó với nhau)."""
    user = _user("0901234582")
    user_id = str(user.id)
    inner = InMemoryStore()
    gate = asyncio.Event()
    stalling = _StallingPutStore(inner, gate)

    thread_id = f"thread-{uuid.uuid4().hex}"
    await _seed_thread(memory_checkpointer, thread_id, [
        HumanMessage("chị muốn làm nail"),
        AIMessage("Dạ, anh chị muốn ngày nào ạ?"),
    ])
    model = scripted([CustomerMemory(preferences=["mới"])], tags=("memory",))
    monkeypatch.setattr(long_term_module, "build_chat_model", lambda **kwargs: model)

    task = asyncio.ensure_future(consolidate_memory(
        test_db, stalling, user, previous_thread_id=thread_id, now=now_utc(),
    ))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    gate.set()
    await asyncio.wait(long_term_module._INFLIGHT, timeout=3)

    cached = await read_memory_cached(inner, user_id)
    assert cached.preferences == ["mới"]


class _StallThenFailPutStore:
    """`aput` đứng chờ `gate` rồi lỗi — mô phỏng "huỷ TRƯỚC khi ghi lỗi"."""

    def __init__(self, inner: BaseStore, gate: asyncio.Event) -> None:
        self._inner = inner
        self._gate = gate
        self._puts = 0

    async def aget(self, namespace, key, **kwargs):
        return await self._inner.aget(namespace, key, **kwargs)

    async def aput(self, namespace, key, value, **kwargs):
        self._puts += 1
        if self._puts == 1:
            await self._gate.wait()
            raise RuntimeError("mongo lỗi sau khi caller đã bỏ cuộc")
        return await self._inner.aput(namespace, key, value, **kwargs)


class _ImmediateFailPutStore:
    """`aput` lỗi NGAY ở lần ghi đầu, không chờ gì — mô phỏng "ghi lỗi TRƯỚC
    khi lệnh huỷ tới", để test còn lại kiểm các khoảng cách (1, 2, 3 bước
    vòng lặp) giữa lúc ghi lỗi và lúc lệnh huỷ thật sự được xử lý."""

    def __init__(self, inner: BaseStore) -> None:
        self._inner = inner

    async def aget(self, namespace, key, **kwargs):
        return await self._inner.aget(namespace, key, **kwargs)

    async def aput(self, namespace, key, value, **kwargs):
        raise RuntimeError("mongo lỗi ngay lập tức")


async def _wait_for_write_task_done() -> None:
    """Chờ tới khi task ghi nền (trong `_INFLIGHT`) tự báo xong — mốc để đếm
    "N bước vòng lặp SAU KHI ghi lỗi" từ một sự kiện quan sát được, không
    phải đoán số `sleep(0)` cần để `consolidate_memory` đi hết các bước TRƯỚC
    lúc ghi (đọc checkpoint, gọi model giả...)."""
    while not long_term_module._INFLIGHT:
        await asyncio.sleep(0)
    write_task = next(iter(long_term_module._INFLIGHT))
    while not write_task.done():
        await asyncio.sleep(0)


async def _run_consolidate_and_cancel(
    test_db, memory_checkpointer, store, user, *, steps_after_write_done: int,
) -> None:
    """Dựng checkpoint + model giả, chạy `consolidate_memory` thành task, chờ
    task ghi nền BÁO XONG, chờ thêm `steps_after_write_done` lượt
    `asyncio.sleep(0)`, rồi huỷ. `task.cancel()` có thể là no-op (lệnh huỷ
    tới sau khi `consolidate_memory` đã tự trả `False` xong) — cả hai trường
    hợp đều hợp lệ, bài test không ép `CancelledError` phải xảy ra."""
    thread_id = f"thread-{uuid.uuid4().hex}"
    await _seed_thread(memory_checkpointer, thread_id, [
        HumanMessage("chị muốn làm nail"),
        AIMessage("Dạ, anh chị muốn ngày nào ạ?"),
    ])
    task = asyncio.ensure_future(consolidate_memory(
        test_db, store, user, previous_thread_id=thread_id, now=now_utc(),
    ))
    await _wait_for_write_task_done()
    for _ in range(steps_after_write_done):
        await asyncio.sleep(0)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    if long_term_module._INFLIGHT:
        await asyncio.wait(long_term_module._INFLIGHT, timeout=3)
    del task


async def test_logs_consolidate_failed_when_cancel_lands_before_the_write_fails(
        test_db, memory_checkpointer, fake_redis, monkeypatch):
    """Huỷ `consolidate_memory` giữa lúc ghi, RỒI task nền lỗi (không phải
    xong việc) — không còn ai `await` lại nó để bắt lỗi (caller đã bỏ cuộc).
    Không có fix này, `asyncio` chỉ tự in "Task exception was never retrieved"
    và log có cấu trúc của mình không có gì; có fix, đúng một
    `memory_consolidate_failed` xuất hiện, mang `user_id`/`turn_id`/`thread_id`
    như mọi log khác của gói, và không còn cảnh báo "never retrieved" nào."""
    user = _user("0901234584")
    user_id = str(user.id)
    inner = InMemoryStore()
    gate = asyncio.Event()
    failing = _StallThenFailPutStore(inner, gate)
    thread_id = f"thread-{uuid.uuid4().hex}"
    await _seed_thread(memory_checkpointer, thread_id, [
        HumanMessage("chị muốn làm nail"),
        AIMessage("Dạ, anh chị muốn ngày nào ạ?"),
    ])
    model = scripted([CustomerMemory(preferences=["mới"])], tags=("memory",))
    monkeypatch.setattr(long_term_module, "build_chat_model", lambda **kwargs: model)

    with _capture_unretrieved_task_warnings() as warnings:
        with structlog.testing.capture_logs() as logs:
            task = asyncio.ensure_future(consolidate_memory(
                test_db, failing, user, previous_thread_id=thread_id, now=now_utc(),
            ))
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

            gate.set()
            await asyncio.wait(long_term_module._INFLIGHT, timeout=3)
            del task
        gc.collect()

    failures = [e for e in logs if e["event"] == "memory_consolidate_failed"]
    assert len(failures) == 1
    assert failures[0]["extra"]["user_id"] == user_id
    assert failures[0]["extra"]["turn_id"] is None
    assert failures[0]["extra"]["thread_id"] == thread_id
    assert failures[0]["extra"]["error_type"] == "RuntimeError"
    assert not any("never retrieved" in w for w in warnings)


@pytest.mark.parametrize("steps_after_write_done", [1, 2, 3])
async def test_logs_consolidate_failed_exactly_once_regardless_of_cancel_timing(
        test_db, memory_checkpointer, fake_redis, monkeypatch, steps_after_write_done):
    """Ghi lỗi TRƯỚC (task ghi nền tự báo xong), lệnh huỷ tới sau 1/2/3 bước
    vòng lặp — đúng ca round 2 nêu ra: nếu một cờ kiểu `caller_gone` được một
    done-callback đăng ký SẴN từ lúc tạo task kiểm tra, có thể nó chạy TRƯỚC
    lúc cờ kịp đặt, bỏ lỡ lỗi ghi vĩnh viễn. Fix hiện tại chỉ thêm
    done-callback MỚI, NGAY lúc bắt được `CancelledError` (nhắm thẳng vào
    task ghi — dù task đó đã xong từ trước hay chưa), nên đúng một
    `memory_consolidate_failed` luôn xuất hiện, bất kể khoảng cách."""
    user = _user(f"090123460{steps_after_write_done}")
    inner = InMemoryStore()
    failing = _ImmediateFailPutStore(inner)
    model = scripted([CustomerMemory(preferences=["mới"])], tags=("memory",))
    monkeypatch.setattr(long_term_module, "build_chat_model", lambda **kwargs: model)

    with _capture_unretrieved_task_warnings() as warnings:
        with structlog.testing.capture_logs() as logs:
            await _run_consolidate_and_cancel(
                test_db, memory_checkpointer, failing, user,
                steps_after_write_done=steps_after_write_done,
            )
        gc.collect()

    failures = [e for e in logs if e["event"] == "memory_consolidate_failed"]
    assert len(failures) == 1
    assert failures[0]["extra"]["error_type"] == "RuntimeError"
    assert not any("never retrieved" in w for w in warnings)


async def test_write_failure_does_not_leak_customer_data_into_logs(
        test_db, memory_checkpointer, fake_redis, monkeypatch):
    """`pymongo.errors.BulkWriteError` chép cả tài liệu lỗi vào `str(exc)` —
    xác nhận bằng chính lớp lỗi thật của `pymongo` trong
    `test_bulk_write_error_message_contains_the_document` (file này; review
    round 2 xác nhận tiền đề này lần đầu bằng một `MongoDBStore` thật, không
    chỉ suy đoán). Một `marker` giả làm "chữ khách" phải không bao giờ lọt vào
    log có cấu trúc, dù caller còn chờ (đường thường) hay đã huỷ (đường
    `_log_dropped_failure`)."""
    from bson.objectid import ObjectId
    from pymongo.errors import BulkWriteError

    marker = f"BÍ-MẬT-CỦA-KHÁCH-{uuid.uuid4().hex}"

    def _make_error() -> BulkWriteError:
        return BulkWriteError({
            "writeErrors": [{
                "index": 0, "code": 11000,
                "errmsg": f"E11000 duplicate key error: {{ preferences: \"{marker}\" }}",
                "op": {"_id": ObjectId(), "data": marker},
            }],
            "writeConcernErrors": [], "nInserted": 0, "nUpserted": 0, "nMatched": 0,
            "nModified": 0, "nRemoved": 0, "upserted": [],
        })

    model = scripted(
        [CustomerMemory(preferences=["mới"]), CustomerMemory(preferences=["mới"])],
        tags=("memory",),
    )
    monkeypatch.setattr(long_term_module, "build_chat_model", lambda **kwargs: model)

    # Ca 1: caller còn chờ bình thường — lỗi lọt qua `except Exception` của
    # `consolidate_memory`.
    class _BulkFailStore:
        def __init__(self, inner):
            self._inner = inner

        async def aget(self, namespace, key, **kwargs):
            return await self._inner.aget(namespace, key, **kwargs)

        async def aput(self, namespace, key, value, **kwargs):
            raise _make_error()

    user1 = _user("0901234610")
    thread1 = f"thread-{uuid.uuid4().hex}"
    await _seed_thread(memory_checkpointer, thread1, [
        HumanMessage("chị muốn làm nail"), AIMessage("Dạ, anh chị muốn ngày nào ạ?"),
    ])
    with structlog.testing.capture_logs() as logs_waiting:
        ok = await consolidate_memory(
            test_db, _BulkFailStore(InMemoryStore()), user1, previous_thread_id=thread1, now=now_utc(),
        )
    assert ok is False
    rendered_waiting = repr(logs_waiting)
    assert marker not in rendered_waiting
    failures_waiting = [e for e in logs_waiting if e["event"] == "memory_consolidate_failed"]
    assert len(failures_waiting) == 1
    assert failures_waiting[0]["extra"]["error_type"] == "BulkWriteError"
    assert failures_waiting[0]["extra"]["error_code"] == 65
    assert "error" not in failures_waiting[0]["extra"]

    # Ca 2: caller đã huỷ — lỗi lọt qua `_log_dropped_failure`.
    class _BulkFailAfterGateStore:
        def __init__(self, inner, gate):
            self._inner = inner
            self._gate = gate

        async def aget(self, namespace, key, **kwargs):
            return await self._inner.aget(namespace, key, **kwargs)

        async def aput(self, namespace, key, value, **kwargs):
            await self._gate.wait()
            raise _make_error()

    user2 = _user("0901234611")
    thread2 = f"thread-{uuid.uuid4().hex}"
    await _seed_thread(memory_checkpointer, thread2, [
        HumanMessage("chị muốn làm nail"), AIMessage("Dạ, anh chị muốn ngày nào ạ?"),
    ])
    gate = asyncio.Event()
    with structlog.testing.capture_logs() as logs_cancelled:
        task = asyncio.ensure_future(consolidate_memory(
            test_db, _BulkFailAfterGateStore(InMemoryStore(), gate), user2,
            previous_thread_id=thread2, now=now_utc(),
        ))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gate.set()
        await asyncio.wait(long_term_module._INFLIGHT, timeout=3)
    rendered_cancelled = repr(logs_cancelled)
    assert marker not in rendered_cancelled
    failures_cancelled = [e for e in logs_cancelled if e["event"] == "memory_consolidate_failed"]
    assert len(failures_cancelled) == 1
    assert failures_cancelled[0]["extra"]["error_type"] == "BulkWriteError"
    assert failures_cancelled[0]["extra"]["error_code"] == 65
    assert "error" not in failures_cancelled[0]["extra"]


async def test_bulk_write_error_message_contains_the_document():
    """Xác nhận tiền đề của fix: `str(BulkWriteError(...))` CÓ mang nguyên
    văn tài liệu lỗi — dựng thẳng lớp lỗi thật của `pymongo` (không mock),
    không phải suy đoán."""
    from pymongo.errors import BulkWriteError

    marker = f"BÍ-MẬT-{uuid.uuid4().hex}"
    exc = BulkWriteError({
        "writeErrors": [{"index": 0, "code": 11000, "errmsg": f"lỗi chứa {marker}"}],
        "writeConcernErrors": [], "nInserted": 0, "nUpserted": 0, "nMatched": 0,
        "nModified": 0, "nRemoved": 0, "upserted": [],
    })
    assert marker in str(exc)
    assert exc.code == 65


async def test_reading_memory_does_not_write_mongo(test_db):
    from langgraph.store.mongodb import MongoDBStore

    from app.agents.salon.memory.store import MEMORY_COLLECTION

    store = MongoDBStore(test_db[MEMORY_COLLECTION].delegate)
    user_id = f"khach-{uuid.uuid4().hex}"
    namespace = (MEMORY_NAMESPACE, user_id)
    await store.aput(namespace, "preferences", {"data": ["thích làm nail"], "updated_at": "2026-01-01T00:00:00+00:00"})

    before = await test_db[MEMORY_COLLECTION].find_one(
        {"namespace_str": f"memories/{user_id}", "key": "preferences"})
    assert before is not None
    before_updated = before["updated_at"]

    for _ in range(3):
        memory = await read_memory_cached(store, user_id)
        assert memory.preferences == ["thích làm nail"]

    after = await test_db[MEMORY_COLLECTION].find_one(
        {"namespace_str": f"memories/{user_id}", "key": "preferences"})
    assert after["updated_at"] == before_updated


# ---------------------------------------------------------------------------
# ContextMiddleware — L0 trong lượt
# ---------------------------------------------------------------------------


async def _make_holder(test_db, user, *, turn_id: str) -> SnapshotHolder:
    await default_hours(test_db)
    return SnapshotHolder(test_db, user, asked_at=now_utc(), thread_id=THREAD_ID, turn_id=turn_id)


def _ctx(user, holder, *, turn_id: str) -> SalonContext:
    return SalonContext(
        user_id=str(user.id),
        turn_id=turn_id,
        thread_id=THREAD_ID,
        asked_at=now_utc(),
        question="xin chào",
        preset=None,
        holder=holder,
    )


async def _run_model_call(mw, ctx, messages) -> Any:
    req = ModelRequest(
        model=None, messages=messages, tools=[],
        state={"messages": messages, "turn_id": ctx.turn_id},
        runtime=SimpleNamespace(context=ctx),
    )

    async def _capture(request: ModelRequest):
        return SimpleNamespace(result=[AIMessage("ok")], structured_response=None)

    return await mw.awrap_model_call(req, _capture)


async def test_context_middleware_reads_memory_once_per_turn_even_without_redis(test_db, monkeypatch):
    monkeypatch.setattr(settings, "redis_url", None)
    user = await a_user(test_db)
    user_id = str(user.id)
    inner = InMemoryStore()
    await _seed(inner, user_id, preferences=["thích sơn gel"])
    store = _CountingStore(inner)

    holder = await _make_holder(test_db, user, turn_id="turn-once")
    ctx = _ctx(user, holder, turn_id="turn-once")
    mw = context_module.ContextMiddleware(test_db, holder, store=store)
    messages = [HumanMessage("xin chào")]

    for i in range(4):
        if i == 2:
            holder.mark_stale()
        await _run_model_call(mw, ctx, messages)

    assert store.aget_calls == 3


async def test_context_middleware_reads_memory_once_per_turn_with_redis(test_db, monkeypatch, fake_redis):
    user = await a_user(test_db)
    user_id = str(user.id)
    inner = InMemoryStore()
    await _seed(inner, user_id, preferences=["thích sơn gel"])

    # Token rule (Task 3 review round 1): một khoá CHƯA TỪNG được xác nhận bỏ
    # qua GET ở lần đọc đầu (coi là cache miss bình thường, không gọi Redis
    # vô ích) — làm ấm cache trước để phép đo dưới đây đúng là "mỗi lượt gọi
    # Redis đúng một lần", không lẫn với lần đầu tiên luôn bị bỏ qua.
    await read_memory_cached(inner, user_id)
    fake_redis.get_calls.clear()

    holder = await _make_holder(test_db, user, turn_id="turn-redis")
    ctx = _ctx(user, holder, turn_id="turn-redis")
    mw = context_module.ContextMiddleware(test_db, holder, store=inner)
    messages = [HumanMessage("xin chào")]

    for i in range(4):
        if i == 2:
            holder.mark_stale()
        await _run_model_call(mw, ctx, messages)

    key = memory_cache_key(user_id)
    assert fake_redis.get_calls.count(key) == 1


async def test_context_middleware_does_not_cache_failed_memory_read_in_turn(test_db, monkeypatch):
    monkeypatch.setattr(settings, "redis_url", None)
    user = await a_user(test_db)
    user_id = str(user.id)
    inner = InMemoryStore()
    await _seed(inner, user_id, preferences=["thích sơn gel"])
    store = _FailingThenAliveStore(inner)
    store.fail = True

    holder = await _make_holder(test_db, user, turn_id="turn-retry")
    ctx = _ctx(user, holder, turn_id="turn-retry")
    mw = context_module.ContextMiddleware(test_db, holder, store=store)
    messages = [HumanMessage("xin chào")]

    first_captured: list[Any] = []

    async def _capture1(request: ModelRequest):
        first_captured.extend(request.messages)
        return SimpleNamespace(result=[AIMessage("ok")])

    req1 = ModelRequest(
        model=None, messages=messages, tools=[],
        state={"messages": messages, "turn_id": "turn-retry"},
        runtime=SimpleNamespace(context=ctx),
    )
    await mw.awrap_model_call(req1, _capture1)
    assert "Customer memory" not in first_captured[0].content

    store.fail = False
    second_captured: list[Any] = []

    async def _capture2(request: ModelRequest):
        second_captured.extend(request.messages)
        return SimpleNamespace(result=[AIMessage("ok")])

    req2 = ModelRequest(
        model=None, messages=messages, tools=[],
        state={"messages": messages, "turn_id": "turn-retry"},
        runtime=SimpleNamespace(context=ctx),
    )
    await mw.awrap_model_call(req2, _capture2)
    assert "Customer memory" in second_captured[0].content
    assert "thích sơn gel" in second_captured[0].content


async def test_context_middleware_does_not_log_stored_memory_on_malformed_record(
        test_db, monkeypatch):
    """Một mục `last_visit` lưu hỏng (`day` không phải ngày hợp lệ) làm
    pydantic ném `ValidationError` CHÉP NGUYÊN VĂN giá trị đó vào message —
    chữ khách (review round 3). `ContextMiddleware` không được log chuỗi đó,
    và lượt vẫn chạy tiếp (không có khối `Customer memory`, không ném ra
    ngoài `awrap_model_call`)."""
    monkeypatch.setattr(settings, "redis_url", None)
    user = await a_user(test_db)
    user_id = str(user.id)
    # Ngắn CÓ CHỦ Ý: pydantic rút gọn `input_value` dài giữa chuỗi khi in lỗi
    # (`'BÍ-MẬT...9861416265f5'`) — marker phải đủ ngắn để không bị rút gọn,
    # nếu không bài test tưởng không rò nhưng thật ra có (chỉ là bị cắt bớt).
    marker = f"BIMAT{uuid.uuid4().hex[:4]}"
    inner = InMemoryStore()
    namespace = (MEMORY_NAMESPACE, user_id)
    await inner.aput(namespace, "last_visit", {
        "data": {"day": marker, "lines": ["ghi chú"]},
        "updated_at": "2026-01-01T00:00:00+00:00",
    })

    holder = await _make_holder(test_db, user, turn_id="turn-malformed")
    ctx = _ctx(user, holder, turn_id="turn-malformed")
    mw = context_module.ContextMiddleware(test_db, holder, store=inner)
    messages = [HumanMessage("xin chào")]

    captured: list[Any] = []

    async def _capture(request: ModelRequest):
        captured.extend(request.messages)
        return SimpleNamespace(result=[AIMessage("ok")])

    req = ModelRequest(
        model=None, messages=messages, tools=[],
        state={"messages": messages, "turn_id": "turn-malformed"},
        runtime=SimpleNamespace(context=ctx),
    )
    with structlog.testing.capture_logs() as logs:
        await mw.awrap_model_call(req, _capture)

    assert marker not in captured[0].content
    assert "Customer memory" not in captured[0].content
    rendered = repr(logs)
    assert marker not in rendered
    failures = [e for e in logs if e["event"] == "memory_read_failed"]
    assert len(failures) == 1
    assert failures[0]["extra"]["user_id"] == user_id
    assert failures[0]["extra"]["error_type"] == "ValidationError"
    assert "error" not in failures[0]["extra"]
