import os

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient

from app.api.deps import get_db
from app.core.config import settings
from app.infrastructure import redis as redis_module
from app.infrastructure.database import drop_legacy_service_id_index, ensure_indexes
from main import app
from tests.fake_redis import FakeAsyncRedis

pytest_plugins = ("pytest_asyncio",)

# Test database settings
# Replica set một node (docker-compose): `directConnection=true` bắt buộc —
# thành viên khai báo `mongo:27017`, máy host không phân giải được tên đó.
TEST_MONGO_URI = "mongodb://localhost:27017/?directConnection=true"
# Chạy song song nhiều bộ test (mỗi worktree một DB) thì đặt biến này.
# `clean_db` xoá sạch DB sau mỗi test, nên chỉ nhận tên có tiền tố của DB test.
TEST_DB_NAME = os.environ.get("TEST_DB_NAME", "chatbot_test_db")
if not TEST_DB_NAME.startswith("chatbot_test_db"):
    raise RuntimeError("TEST_DB_NAME phải bắt đầu bằng chatbot_test_db")


@pytest_asyncio.fixture
async def test_db():
    """Fresh Motor connection per test — avoids event-loop mismatch with pytest-asyncio 0.23."""
    client = AsyncIOMotorClient(TEST_MONGO_URI, tz_aware=True)
    db = client[TEST_DB_NAME]
    yield db
    client.close()


@pytest.fixture
def override_get_db(test_db):
    """Override the get_db dependency for testing."""
    def _override_get_db():
        return test_db
    return _override_get_db


@pytest.fixture
def test_app(override_get_db):
    """Create test FastAPI application."""
    app.dependency_overrides[get_db] = override_get_db
    yield app
    app.dependency_overrides.clear()


@pytest.fixture
def client(test_app):
    """Create test client."""
    return TestClient(test_app)


@pytest_asyncio.fixture
async def async_client(test_app):
    """Create async test client."""
    async with AsyncClient(
        transport=ASGITransport(app=test_app), base_url="http://test"
    ) as ac:
        yield ac


@pytest_asyncio.fixture(autouse=True)
async def clean_db(test_db):
    """Mỗi test bắt đầu từ DB trống nhưng đã có index."""
    for name in await test_db.list_collection_names():
        if not name.startswith("system."):
            await test_db[name].delete_many({})
    await drop_legacy_service_id_index(test_db)
    await ensure_indexes(test_db)
    yield


@pytest.fixture(autouse=True)
def memory_checkpointer():
    """Graph trong test KHÔNG bao giờ ghi checkpoint vào Mongo thật.

    `.env` trỏ `MONGO_DB_NAME` về DB dev; `get_checkpointer()` tự tạo
    `MongoDBSaver` trên DB đó nếu chưa có gì được đặt. Mỗi test nhận một
    `InMemorySaver` mới, xong thì trả lại giá trị cũ.
    """
    from langgraph.checkpoint.memory import InMemorySaver

    from app.agents import checkpoint
    from app.agents.salon.orchestrator.graph import reset_salon_graph
    previous = checkpoint._checkpointer
    saver = InMemorySaver()
    checkpoint.set_checkpointer(saver)
    reset_salon_graph()
    yield saver
    reset_salon_graph()
    checkpoint.set_checkpointer(previous)


@pytest.fixture(autouse=True)
def _no_real_redis(monkeypatch):
    """Không test nào được chạm Redis thật trên máy dev — test tự đặt lại
    `settings.redis_url` (vd. `test_redis_infrastructure.py`) ghi đè giá trị
    này qua cùng `monkeypatch`, nên vẫn chạy đúng như trước."""
    monkeypatch.setattr(settings, "redis_url", None)
    redis_module.reset_redis_for_tests()
    yield
    redis_module.reset_redis_for_tests()


@pytest.fixture
def fake_redis(monkeypatch):
    client = FakeAsyncRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: client)
    return client


@pytest.fixture(autouse=True)
def memory_store():
    """Graph trong test KHÔNG bao giờ ghi bộ nhớ dài hạn vào Mongo thật — như
    `memory_checkpointer`, mỗi test nhận một `InMemoryStore` mới."""
    from langgraph.store.memory import InMemoryStore

    from app.agents.salon.memory import store as memory_store_module
    previous = memory_store_module._store
    store = InMemoryStore()
    memory_store_module.set_store(store)
    yield store
    memory_store_module.set_store(previous)
