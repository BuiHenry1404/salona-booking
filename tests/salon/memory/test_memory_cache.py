"""TDD cho Task 4 (bản nhớ trí nhớ dài hạn, L0 trong lượt + L1 Redis).

`InMemoryStore` bọc đếm `aget` để kiểm "đọc một lần cho cả lượt" — không
dùng Mongo thật ở phần đọc (phần ghi/consolidate đã có `test_long_term.py`);
một test riêng (`test_reading_memory_does_not_write_mongo`) dùng
`MongoDBStore` thật trên `test_db` như `tests/salon/turn/test_native_booking_flows.py`.
"""
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore

from app.agents.salon.memory import long_term as long_term_module
from app.agents.salon.memory.long_term import (
    MEMORY_CACHE_TTL_SECONDS,
    MEMORY_NAMESPACE,
    CustomerMemory,
    memory_cache_key,
    read_memory,
    read_memory_cached,
)
from app.agents.salon.orchestrator.middleware import context as context_module
from app.agents.salon.orchestrator.state import SalonContext
from app.agents.salon.shared.context import SnapshotHolder
from app.core.clock import now_utc
from app.core.config import settings
from tests.salon.subagents import a_user, default_hours

THREAD_ID = "thread-memory-cache"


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


async def test_consolidation_replaces_the_cached_memory(fake_redis):
    inner = InMemoryStore()
    user_id = f"khach-{uuid.uuid4().hex}"
    namespace = (MEMORY_NAMESPACE, user_id)
    await inner.aput(namespace, "preferences", {"data": ["cũ"], "updated_at": "2026-01-01T00:00:00+00:00"})
    await inner.aput(namespace, "last_visit", {
        "data": {"day": "2026-01-01", "lines": ["lần trước cắt tóc"]},
        "updated_at": "2026-01-01T00:00:00+00:00",
    })
    warmed = await read_memory_cached(inner, user_id)
    assert warmed.preferences == ["cũ"]

    await long_term_module._write_and_refresh(
        inner, user_id, namespace,
        CustomerMemory(preferences=["mới"], last_visit=None), now_utc(),
    )

    again = await read_memory_cached(inner, user_id)
    assert again.preferences == ["mới"]
    assert again.last_visit is not None and again.last_visit.lines == ["lần trước cắt tóc"]


async def test_partial_consolidation_drops_old_cache(fake_redis):
    inner = InMemoryStore()
    user_id = f"khach-{uuid.uuid4().hex}"
    namespace = (MEMORY_NAMESPACE, user_id)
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
    with pytest.raises(RuntimeError):
        await long_term_module._write_and_refresh(
            flaky, user_id, namespace, CustomerMemory(preferences=["mới"], notes=["ghi chú"]), now_utc(),
        )

    actual = await read_memory(inner, user_id)
    cached = await read_memory_cached(inner, user_id)
    assert cached.preferences == actual.preferences
    assert cached.notes == actual.notes


async def test_timeout_during_write_still_caches_the_final_memory(fake_redis):
    inner = InMemoryStore()
    user_id = f"khach-{uuid.uuid4().hex}"
    namespace = (MEMORY_NAMESPACE, user_id)
    gate = asyncio.Event()
    stalling = _StallingPutStore(inner, gate)

    task = asyncio.ensure_future(long_term_module._write_and_refresh(
        stalling, user_id, namespace, CustomerMemory(preferences=["mới"]), now_utc(),
    ))
    outer = asyncio.ensure_future(asyncio.shield(task))
    await asyncio.sleep(0.05)
    outer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await outer

    gate.set()
    await task

    final = await read_memory(inner, user_id)
    cached = await read_memory_cached(inner, user_id)
    assert cached.preferences == final.preferences == ["mới"]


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


async def test_context_middleware_reads_memory_once_per_turn_even_without_redis(test_db, monkeypatch, fake_redis):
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


async def test_context_middleware_does_not_cache_failed_memory_read_in_turn(test_db, monkeypatch, fake_redis):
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
