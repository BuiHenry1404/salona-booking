"""Canh số lần gọi MongoDB thật của một lượt chat — Redis bật thì danh mục,
giờ/trạng thái tiệm và trí nhớ khách không còn chạm Mongo nữa; tắt Redis thì
lượt vẫn trả lời nhưng phải đọc lại Mongo (Global Constraints, Task 6).

Đếm bằng `pymongo.monitoring.CommandListener` gắn vào CẢ hai client: Motor
(app dùng cho `db`) và `MongoClient` đồng bộ (checkpointer + store bộ nhớ dài
hạn chạy trong thread executor, nên bộ đếm phải khoá threading, không phải
asyncio). Chỉ đếm lệnh trên đúng `TEST_DB_NAME`, để runner khác (vd.
`evals/runner.py`, test khác chạy song song) không làm lệch số.

Cả hai test CÙNG đi qua `_scripted_turn_table` — một kịch bản y hệt (script
model y hệt `test_price_question_is_answered_from_the_catalogue`, cùng thứ
tự: seed, lượt ấm, đợi việc nền, xoá bộ đếm, lượt đo, đợi việc nền lần nữa) —
để hai bảng so được thẳng với nhau: CÙNG là lượt thứ hai, khác nhau đúng một
biến (Redis bật hay tắt), không lệch vì khác lượt như trước.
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
from app.infrastructure import redis as redis_module
from app.services.appointment import AppointmentService
from tests.conftest import TEST_DB_NAME, TEST_MONGO_URI
from tests.fake_redis import FakeAsyncRedis
from tests.fakes import tool_call
from tests.salon.subagents import (
    a_user,
    default_hours,
    result,
    seed_mock_catalogue,
    tomorrow_at,
)
from tests.salon.turn.test_run import (  # noqa: F401
    completed,
    haircut_price,
    no_azure,
    orchestrator,
    subagents,
    turn,
)

GOOD_ANSWER = "Dạ cắt tóc nữ từ 100 nghìn tới 150 nghìn ạ."

# Bốn collection Redis phải hấp thụ hoàn toàn khi bật (điểm 1, 6, 8 của plan
# đã duyệt) — lượt đo không được chạm Mongo cho bất kỳ collection nào trong số
# này. `rate_limits` tách riêng: Redis bật vẫn ghi hạn mức TIN NHẮN vào Mongo
# (không đổi), chỉ hạn mức LỜI GỌI AI (Task 5, khoá `quota:llm:...`) chuyển
# hẳn sang Redis — nên `rate_limits` khác nhau giữa hai ca nhưng không về 0.
REDIS_SAVED_COLLECTIONS = {"services", "shop_hours", "shop_status", "salon_memories"}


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

    def snapshot(self) -> dict[str, int]:
        """Bản chụp độc lập — không bị việc đếm tiếp sau đó làm thay đổi."""
        with self._lock:
            return dict(self.counts)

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


async def _drain_background_work() -> None:
    """Đợi việc chạy nền của MỘT lượt (vd. gom trí nhớ dài hạn — `_shielded`
    trong `run.py`, `long_term.py`) xong HẲN trước khi đổi pha (ấm/đo/xoá bộ
    đếm) — không đợi thì việc nền của lượt trước có thể ghi Mongo SAU khi ta
    đã xoá bộ đếm, làm lượt sau bị tính nhầm việc của lượt trước. Assert sau
    khi chờ: hết hạn (3s) mà vẫn còn việc treo đó thì test phải hỏng rõ ràng,
    không được âm thầm đếm tiếp như thể đã xong."""
    if run_module._INFLIGHT:
        await asyncio.wait(set(run_module._INFLIGHT), timeout=3)
        assert not run_module._INFLIGHT, "turn background work still pending after 3s"
    if long_term_module._INFLIGHT:
        await asyncio.wait(set(long_term_module._INFLIGHT), timeout=3)
        assert not long_term_module._INFLIGHT, "memory consolidation still pending after 3s"


async def _run_price_turn(db, user, monkeypatch):
    """Kịch bản của `test_price_question_is_answered_from_the_catalogue`."""
    orchestrator(monkeypatch, [
        tool_call("service_task", {"request": "Price of a women's haircut.", "purpose": "inquiry"}),
        haircut_price("từ 100 nghìn tới 150 nghìn"),
    ])
    subagents(monkeypatch, [tool_call("search_services", {"query": "cắt tóc nữ"}), result(status="ok")])
    return completed(await turn(db, user, "cắt tóc nữ giá bao nhiêu em"))


async def _scripted_turn_table(
        db, counter: CommandCounter, monkeypatch, phone: str, *, before_warm_up=None) -> dict[str, int]:
    """Seed, một lượt ấm, đợi việc nền, xoá bộ đếm, MỘT lượt đo, đợi việc nền
    lần nữa — dùng CHUNG cho ca Redis bật lẫn tắt để hai bảng so được thẳng
    với nhau (cùng là "lượt thứ hai"). Trả về bản chụp collection->số lệnh
    của riêng lượt đo.

    Các assert ở giữa không phụ thuộc Redis bật hay tắt — chúng xác nhận
    listener THẬT SỰ đếm được trên từng collection mà lượt đo sau đó kỳ vọng
    bằng 0 (Redis bật) hay lớn hơn 0 (Redis tắt); một listener ghi rỗng sẽ bị
    bắt ngay ở đây thay vì âm thầm cho qua.

    `before_warm_up(db, user, ids)`: móc tuỳ chọn chạy SAU khi tạo khách,
    TRƯỚC lượt ấm (vd. đặt sẵn một lịch hẹn có dịch vụ) — không ảnh hưởng hai
    test gốc vì mặc định là `None`."""
    await default_hours(db)
    ids = await seed_mock_catalogue(db)
    # `upsert_many`/`set_hours` tự ghi ngay vào Mongo (rồi ghi đè bản nhớ Redis
    # nếu Redis đang bật — điểm 2 của plan); các lệnh insert/update ở đây luôn
    # xảy ra dù Redis bật hay tắt.
    assert counter.calls_to("services") > 0, counter.table()
    assert counter.calls_to("shop_hours") > 0, counter.table()
    user = await a_user(db, phone=phone)
    if before_warm_up is not None:
        await before_warm_up(db, user, ids)

    warm_up = await _run_price_turn(db, user, monkeypatch)
    assert warm_up["answer"] == GOOD_ANSWER
    await _drain_background_work()
    # Lượt ấm luôn đọc thật từ Mongo cho hai collection này (TTL 30s của trạng
    # thái tiệm chưa ai ghi; trí nhớ của khách MỚI này thì đọc lần đầu) — dù
    # Redis bật hay tắt.
    assert counter.calls_to("shop_status") > 0, counter.table()
    assert counter.calls_to("salon_memories") > 0, counter.table()

    counter.clear()
    done = await _run_price_turn(db, user, monkeypatch)
    await _drain_background_work()
    assert done["answer"] == GOOD_ANSWER

    return counter.snapshot()


async def test_price_turn_reads_nothing_from_mongo_once_redis_is_warm(
        test_db, monkeypatch, counted_mongo, fake_redis):
    counted_db, counter = counted_mongo

    table = await _scripted_turn_table(counted_db, counter, monkeypatch, phone="0911111111")

    assert table.get("services", 0) == 0, table
    assert table.get("shop_hours", 0) == 0, table
    assert table.get("shop_status", 0) == 0, table
    assert table.get("salon_memories", 0) == 0, table
    # Chỉ còn hạn mức tin nhắn (RateLimitService.check_and_hit với turn_id):
    # update (đăng ký $inc), aggregate (đếm cửa sổ), insert (ghi dấu) — hạn
    # mức lời gọi AI (Task 5) đã chuyển hẳn sang Redis, không còn ở đây.
    assert table.get("rate_limits", 0) == 3, table


async def test_price_turn_without_redis_still_reads_mongo(test_db, monkeypatch, counted_mongo):
    """Không Redis: lượt vẫn phải trả lời được VÀ đọc lại Mongo cho đúng các
    collection mà ca Redis-bật ở trên không còn chạm — so trực tiếp với một
    lượt Redis-bật chạy CÙNG kịch bản trong chính test này (không phải con số
    đóng cứng), để phần tiết kiệm được chứng minh đến TỪ Redis và chỉ từ
    Redis: mọi collection khác phải giữ nguyên số lệnh giữa hai ca."""
    counted_db, counter = counted_mongo

    fake_client = FakeAsyncRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: fake_client)
    table_on = await _scripted_turn_table(counted_db, counter, monkeypatch, phone="0911111111")

    monkeypatch.setattr(redis_module, "get_redis", lambda: None)
    redis_module.reset_redis_for_tests()
    counter.clear()
    table_off = await _scripted_turn_table(counted_db, counter, monkeypatch, phone="0922222222")

    for name in sorted(REDIS_SAVED_COLLECTIONS):
        assert table_off.get(name, 0) > 0, (name, table_on, table_off)
    # Trí nhớ khách đọc ĐÚNG MỘT lần mỗi lượt (`SnapshotHolder` L0 giữ trong
    # RAM suốt lượt — điểm 6 của plan); mất cái giữ đó (đọc lại mỗi vòng gọi
    # model) sẽ làm con số này tăng mà vòng lặp `>0` ở trên không bắt được.
    assert table_off.get("salon_memories", 0) == 3, table_off
    assert table_off.get("rate_limits", 0) > table_on.get("rate_limits", 0), (table_on, table_off)

    other = (set(table_on) | set(table_off)) - REDIS_SAVED_COLLECTIONS - {"rate_limits"}
    mismatches = {
        name: (table_on.get(name, 0), table_off.get(name, 0))
        for name in other
        if table_on.get(name, 0) != table_off.get(name, 0)
    }
    assert not mismatches, (table_on, table_off)


async def test_customer_with_an_appointment_reads_names_from_redis(
        test_db, monkeypatch, counted_mongo, fake_redis):
    """Khách đã có MỘT lịch hẹn kèm dịch vụ TRƯỚC lượt ấm — mỗi lượt,
    `load_snapshot` (`app/agents/salon/shared/context.py`) tra tên dịch vụ
    của lịch sắp tới qua `ServiceCatalogService.lookup_by_ids` để dựng dòng
    "CONFIRMED BOOKINGS" trong bối cảnh, DÙ câu hỏi của khách không liên quan
    gì tới lịch đó. Đường tra này khác với `search_services`/`list()` (dùng
    cho câu hỏi giá) nhưng đi CHUNG một khoá Redis (`services:all:<db>`),
    nên lượt đo vẫn phải thấy `services == 0`."""
    counted_db, counter = counted_mongo

    async def book_haircut_tomorrow(db, user, ids):
        await AppointmentService(db).create(
            user, tomorrow_at(10), None, service_ids=[ids["Cắt tóc nữ"]])

    table = await _scripted_turn_table(
        counted_db, counter, monkeypatch, phone="0933333333", before_warm_up=book_haircut_tomorrow)

    assert table.get("services", 0) == 0, table
