"""Canh số lần gọi MongoDB thật của một lượt chat — Redis bật thì danh mục,
giờ/trạng thái tiệm và trí nhớ khách không còn chạm Mongo nữa; tắt Redis thì
lượt vẫn trả lời nhưng phải đọc lại Mongo (Global Constraints, Task 6).

Đếm bằng `pymongo.monitoring.CommandListener` gắn vào CẢ hai client: Motor
(app dùng cho `db`) và `MongoClient` đồng bộ (checkpointer + store bộ nhớ dài
hạn chạy trong thread executor, nên bộ đếm phải khoá threading, không phải
asyncio). Chỉ đếm lệnh trên đúng `TEST_DB_NAME`, để runner khác (vd.
`evals/runner.py`, test khác chạy song song) không làm lệch số.
"""
import asyncio
import threading
from collections import Counter

import pytest
from langgraph.checkpoint.mongodb import MongoDBSaver
from langgraph.store.mongodb import MongoDBStore
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import MongoClient, monitoring

from app.agents import checkpoint
from app.agents.salon.memory import long_term as long_term_module
from app.agents.salon.memory import store as memory_store_module
from app.agents.salon.turn import run as run_module
from tests.conftest import TEST_DB_NAME, TEST_MONGO_URI
from tests.fakes import tool_call
from tests.salon.subagents import a_user, default_hours, result, seed_mock_catalogue
from tests.salon.turn.test_run import (  # noqa: F401
    completed,
    haircut_price,
    no_azure,
    orchestrator,
    subagents,
    turn,
)


class CommandCounter(monitoring.CommandListener):
    """Đếm lệnh Mongo theo collection, chỉ trên `db_name`. Dùng chung cho cả
    Motor và `MongoClient` đồng bộ (client đồng bộ chạy trong thread
    executor của LangGraph — `threading.Lock`, không phải `asyncio.Lock`)."""

    def __init__(self, db_name: str):
        self.db_name = db_name
        self._lock = threading.Lock()
        self.counts: Counter[str] = Counter()

    @staticmethod
    def _collection_for(event) -> str | None:
        name = event.command_name
        if name == "getMore":
            return event.command.get("collection")
        value = event.command.get(name)
        return value if isinstance(value, str) else None

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.database_name != self.db_name:
            return
        collection = self._collection_for(event)
        if collection is None:
            return
        with self._lock:
            self.counts[collection] += 1

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass

    def calls_to(self, collection: str) -> int:
        with self._lock:
            return self.counts[collection]

    def clear(self) -> None:
        with self._lock:
            self.counts.clear()

    def table(self) -> str:
        with self._lock:
            return ", ".join(f"{name}={count}" for name, count in sorted(self.counts.items())) or "(empty)"


@pytest.fixture
def counted_mongo():
    """Client Motor + `MongoClient` riêng, CÙNG một `CommandCounter`, trỏ vào
    `TEST_MONGO_URI`/`TEST_DB_NAME` — tách khỏi `test_db` (không listener) để
    việc dọn dẹp/seed ở `clean_db` không lẫn vào số đếm của lượt chat."""
    counter = CommandCounter(TEST_DB_NAME)
    motor_client = AsyncIOMotorClient(TEST_MONGO_URI, tz_aware=True, event_listeners=[counter])
    sync_client = MongoClient(TEST_MONGO_URI, tz_aware=True, event_listeners=[counter])
    db = motor_client[TEST_DB_NAME]

    previous_checkpointer = checkpoint._checkpointer
    previous_store = memory_store_module._store
    checkpoint.set_checkpointer(
        MongoDBSaver(sync_client, db_name=TEST_DB_NAME, serde=checkpoint.make_serde()))
    memory_store_module.set_store(
        MongoDBStore(sync_client[TEST_DB_NAME][memory_store_module.MEMORY_COLLECTION]))

    yield db, counter

    checkpoint.set_checkpointer(previous_checkpointer)
    memory_store_module.set_store(previous_store)
    motor_client.close()
    sync_client.close()


async def _run_price_turn(db, user, monkeypatch):
    """Kịch bản của `test_price_question_is_answered_from_the_catalogue`."""
    orchestrator(monkeypatch, [
        tool_call("service_task", {"request": "Price of a women's haircut.", "purpose": "inquiry"}),
        haircut_price("từ 100 nghìn tới 150 nghìn"),
    ])
    subagents(monkeypatch, [tool_call("search_services", {"query": "cắt tóc nữ"}), result(status="ok")])
    return completed(await turn(db, user, "cắt tóc nữ giá bao nhiêu em"))


async def test_price_turn_reads_nothing_from_mongo_once_redis_is_warm(
        test_db, monkeypatch, counted_mongo, fake_redis):
    counted_db, counter = counted_mongo
    # Seed/giờ mở cửa qua CHÍNH `counted_db` (không phải `test_db`): `upsert_many`
    # và `set_hours` tự ghi đè bản nhớ Redis ngay khi ghi (điểm 2 của plan), nên
    # danh mục/giờ mở cửa đã ấm SẴN sau bước này — các lệnh insert/update ở
    # đây chứng minh listener thật sự đếm được trên "services"/"shop_hours"
    # trước khi ta xoá danh sách và đo lượt hỏi giá.
    await default_hours(counted_db)
    await seed_mock_catalogue(counted_db)
    user = await a_user(counted_db)
    assert counter.calls_to("services") > 0, counter.table()
    assert counter.calls_to("shop_hours") > 0, counter.table()

    warm_up = await _run_price_turn(counted_db, user, monkeypatch)
    assert warm_up["answer"] == "Dạ cắt tóc nữ từ 100 nghìn tới 150 nghìn ạ."
    # Lượt ấm đọc trạng thái tiệm (TTL ngắn, 30s — chưa có `cache_set` nào
    # trước đó) và trí nhớ khách (lần đầu của khách này) thật từ Mongo — hai
    # collection còn lại mà lượt đo sau đây kỳ vọng KHÔNG chạm nữa.
    assert counter.calls_to("shop_status") > 0, counter.table()
    assert counter.calls_to("salon_memories") > 0, counter.table()
    counter.clear()

    done = await _run_price_turn(counted_db, user, monkeypatch)

    # Chờ việc chạy nền của lượt (vd. gom trí nhớ dài hạn) xong trước khi đếm,
    # như các test lân cận — lượt này không mở thread mới nên không có việc
    # nào chạy nền, nhưng chờ vẫn vô hại và giữ test ổn định nếu code đổi.
    if run_module._INFLIGHT:
        await asyncio.wait(set(run_module._INFLIGHT), timeout=3)
    if long_term_module._INFLIGHT:
        await asyncio.wait(set(long_term_module._INFLIGHT), timeout=3)

    table = counter.table()
    assert counter.calls_to("services") == 0, table
    assert counter.calls_to("shop_hours") == 0, table
    assert counter.calls_to("shop_status") == 0, table
    assert counter.calls_to("salon_memories") == 0, table
    # Chỉ còn hạn mức tin nhắn (RateLimitService.check_and_hit với turn_id):
    # update (đăng ký $inc), aggregate (đếm cửa sổ), insert (ghi dấu).
    assert counter.calls_to("rate_limits") == 3, table
    assert done["answer"] == "Dạ cắt tóc nữ từ 100 nghìn tới 150 nghìn ạ."


async def test_price_turn_without_redis_still_reads_mongo(test_db, monkeypatch, counted_mongo):
    """Không `fake_redis`: `_no_real_redis` (autouse) đã đặt `redis_url=None`,
    nên lượt chạy với Redis tắt hẳn — phải vẫn trả lời được, và phải đọc lại
    MongoDB cho danh mục dịch vụ mỗi lần, vì không còn Redis nào để tin."""
    counted_db, counter = counted_mongo
    await default_hours(counted_db)
    await seed_mock_catalogue(counted_db)
    user = await a_user(counted_db)
    counter.clear()

    done = await _run_price_turn(counted_db, user, monkeypatch)

    table = counter.table()
    assert done["answer"] == "Dạ cắt tóc nữ từ 100 nghìn tới 150 nghìn ạ."
    assert counter.calls_to("services") > 0, table
