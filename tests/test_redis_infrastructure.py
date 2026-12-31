"""Review fix (Task 10, finding 4): `ping_redis()` lỗi lúc lifespan phải tắt
Redis hẳn cho tiến trình, và client phải có timeout socket ngắn (một lượt
chat có trần 60s — Redis treo không được kéo cả lượt theo).

Task 3: một lượt đặt lịch gọi Redis hơn 20 lần, Redis treo tốn tới 1s mỗi
lệnh — vài lỗi liên tiếp phải tạm ngưng gọi Redis (`_readable_client`) thay vì
chờ hết giờ ở từng lệnh, và không bao giờ được để một bản ghi cũ đè lên bản
mới khi các lệnh Redis chạy chồng nhau."""
import asyncio

import pytest

from app.core.config import settings
from app.infrastructure import redis as redis_module
from tests.fake_redis import FakeAsyncRedis

pytestmark = pytest.mark.asyncio


class _FakeClock:
    """Đồng hồ giả cho `redis_module._now` — test tự đẩy thời gian, không phụ
    thuộc đồng hồ thật hay đồng hồ của asyncio."""

    def __init__(self, start: float = 0.0):
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class _GatedSetRedis(FakeAsyncRedis):
    """Chặn ĐÚNG lệnh `set` đầu tiên tới khi `release_first_set()` được gọi —
    mô phỏng lệnh `set` của một lần đọc đang treo trong khi một `cache_set`
    khác chạy xong trước nó."""

    def __init__(self):
        super().__init__()
        self.first_set_started = asyncio.Event()
        self._gate = asyncio.Event()
        self._armed = True

    async def set(self, key, value, ex=None):
        if self._armed:
            self._armed = False
            self.first_set_started.set()
            await self._gate.wait()
        return await super().set(key, value, ex=ex)

    def release_first_set(self) -> None:
        self._gate.set()


@pytest.fixture(autouse=True)
def _reset_redis_module():
    redis_module.reset_redis_for_tests()
    yield
    redis_module.reset_redis_for_tests()


def test_get_redis_client_has_short_socket_timeouts(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", "redis://localhost:6399/0")

    client = redis_module.get_redis()

    assert client is not None
    kwargs = client.connection_pool.connection_kwargs
    assert kwargs.get("socket_connect_timeout") == redis_module._SOCKET_CONNECT_TIMEOUT
    assert kwargs.get("socket_timeout") == redis_module._SOCKET_TIMEOUT


async def test_failed_ping_pauses_redis_for_30_seconds(monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    # Cổng 1 không ai lắng nghe — connection refused gần như ngay lập tức,
    # không cần chờ hết timeout để test nhanh.
    monkeypatch.setattr(settings, "redis_url", "redis://localhost:1/0")

    ok = await redis_module.ping_redis()

    assert ok is False
    assert redis_module._readable_client() is None

    clock.advance(31)
    # Hết giờ nghỉ: Redis được dùng lại (không tắt vĩnh viễn tới khi restart).
    assert redis_module._readable_client() is not None


async def test_successful_ping_keeps_redis_enabled(monkeypatch):
    class FakeClient:
        async def ping(self):
            return True

    monkeypatch.setattr(redis_module, "get_redis", lambda: FakeClient())

    ok = await redis_module.ping_redis()

    assert ok is True
    assert redis_module._readable_client() is not None


def test_unset_redis_url_returns_none_without_building_a_client(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", None)

    assert redis_module.get_redis() is None


async def test_cache_set_returns_true_when_written(fake_redis):
    ok = await redis_module.cache_set("k", "v", 60, encode=lambda v: v)

    assert ok is True
    assert fake_redis.store["k"] == "v"


async def test_cache_set_returns_false_when_redis_off(monkeypatch):
    monkeypatch.setattr(redis_module, "get_redis", lambda: None)

    ok = await redis_module.cache_set("k", "v", 60, encode=lambda v: v)

    assert ok is False


async def test_cache_set_returns_false_when_write_fails(fake_redis):
    fake_redis.fail = True

    ok = await redis_module.cache_set("k", "v", 60, encode=lambda v: v)

    assert ok is False


async def test_repeated_failures_pause_redis_for_30_seconds(fake_redis, monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    fake_redis.fail = True

    loader_calls = {"n": 0}

    async def loader():
        loader_calls["n"] += 1
        return "mongo-value"

    for _ in range(5):
        value = await redis_module.cache_get_or_load(
            "k", 60, loader, encode=lambda v: v, decode=lambda v: v
        )
        assert value == "mongo-value"
        clock.advance(1)

    assert loader_calls["n"] == 5
    assert len(fake_redis.get_calls) == 3


async def test_burst_of_timeouts_does_not_pause(fake_redis, monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    fake_redis.fail = True

    async def loader():
        return "mongo-value"

    for _ in range(50):
        await redis_module.cache_get_or_load(
            "k", 60, loader, encode=lambda v: v, decode=lambda v: v
        )

    fake_redis.fail = False
    before = len(fake_redis.get_calls)
    await redis_module.cache_get_or_load("k", 60, loader, encode=lambda v: v, decode=lambda v: v)

    assert len(fake_redis.get_calls) == before + 1


async def test_scattered_failures_do_not_pause_redis(fake_redis, monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)

    async def loader():
        return "mongo-value"

    for fail in (True, True, False, True, True):
        fake_redis.fail = fail
        await redis_module.cache_get_or_load(
            "k", 60, loader, encode=lambda v: v, decode=lambda v: v
        )
        clock.advance(1)

    fake_redis.fail = False
    before = len(fake_redis.get_calls)
    await redis_module.cache_get_or_load("k", 60, loader, encode=lambda v: v, decode=lambda v: v)

    assert len(fake_redis.get_calls) == before + 1


async def test_redis_is_used_again_after_cooldown(fake_redis, monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    fake_redis.fail = True

    async def loader():
        return "mongo-value"

    for _ in range(3):
        await redis_module.cache_get_or_load(
            "k", 60, loader, encode=lambda v: v, decode=lambda v: v
        )
        clock.advance(1)

    assert len(fake_redis.get_calls) == 3  # đã bắt đầu nghỉ

    clock.advance(31)
    fake_redis.fail = False
    await redis_module.cache_get_or_load("k", 60, loader, encode=lambda v: v, decode=lambda v: v)

    assert len(fake_redis.get_calls) == 4


async def test_write_during_cooldown_marks_key_dirty(fake_redis, monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)
    fake_redis.fail = True

    async def loader():
        return "mongo-value"

    for _ in range(3):
        await redis_module.cache_get_or_load(
            "k", 60, loader, encode=lambda v: v, decode=lambda v: v
        )
        clock.advance(1)

    fake_redis.fail = False
    set_calls_before = len(fake_redis.set_calls)

    ok = await redis_module.cache_set("k", "written-during-cooldown", 60, encode=lambda v: v)

    assert ok is False
    assert len(fake_redis.set_calls) == set_calls_before  # không gọi Redis lúc đang nghỉ

    clock.advance(31)
    value = await redis_module.cache_get_or_load(
        "k", 60, loader, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "mongo-value"


async def test_failed_write_through_never_serves_old_value(fake_redis, monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(redis_module, "_now", clock)

    await redis_module.cache_set("k", "old-value", 60, encode=lambda v: v)

    fake_redis.fail = True
    for _ in range(3):
        await redis_module.cache_set("k", "new-value", 60, encode=lambda v: v)
        clock.advance(1)

    clock.advance(31)
    fake_redis.fail = False

    async def loader():
        return "new-value"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "new-value"
    assert fake_redis.store["k"] == "new-value"

    loader_calls = {"n": 0}

    async def loader2():
        loader_calls["n"] += 1
        return "should-not-be-used"

    value2 = await redis_module.cache_get_or_load(
        "k", 60, loader2, encode=lambda v: v, decode=lambda v: v
    )

    assert value2 == "new-value"
    assert loader_calls["n"] == 0  # đọc thẳng từ Redis, không cần loader nữa


async def test_bad_content_is_overwritten_without_cooldown(fake_redis):
    fake_redis.store["k"] = "{hỏng"

    def encode(value):
        return str(value)

    def decode(raw):
        if raw == "mongo":
            return "mongo"
        raise ValueError("bad content")

    async def loader():
        return "mongo"

    value = await redis_module.cache_get_or_load("k", 60, loader, encode=encode, decode=decode)

    assert value == "mongo"
    assert fake_redis.store["k"] == "mongo"

    loader_calls = {"n": 0}

    async def loader2():
        loader_calls["n"] += 1
        return "should-not-be-used"

    value2 = await redis_module.cache_get_or_load("k", 60, loader2, encode=encode, decode=decode)

    assert value2 == "mongo"
    assert loader_calls["n"] == 0  # dữ liệu hỏng không tính là Redis hỏng — không nghỉ


async def test_inflight_read_never_overwrites_a_newer_value(fake_redis):
    loader_started = asyncio.Event()
    release_loader = asyncio.Event()

    async def slow_loader():
        loader_started.set()
        await release_loader.wait()
        return "old-value"

    read_task = asyncio.create_task(
        redis_module.cache_get_or_load("k", 60, slow_loader, encode=lambda v: v, decode=lambda v: v)
    )
    await loader_started.wait()

    ok = await redis_module.cache_set("k", "new-value", 60, encode=lambda v: v)
    assert ok is True

    release_loader.set()
    value = await read_task

    assert value == "old-value"  # giá trị trả về cho NGƯỜI GỌI lần đọc này
    assert fake_redis.store["k"] == "new-value"  # nhưng Redis vẫn giữ giá mới hơn

    # Lặp lại, lần này cache_set của người ghi bị lỗi — khoá vẫn phải dirty để
    # lần đọc kế lấy lại đúng giá mới từ Mongo thay vì tin một bản Redis cũ.
    loader_started2 = asyncio.Event()
    release_loader2 = asyncio.Event()

    async def slow_loader2():
        loader_started2.set()
        await release_loader2.wait()
        return "old-value-2"

    read_task2 = asyncio.create_task(
        redis_module.cache_get_or_load(
            "k2", 60, slow_loader2, encode=lambda v: v, decode=lambda v: v
        )
    )
    await loader_started2.wait()

    fake_redis.fail = True
    ok2 = await redis_module.cache_set("k2", "new-value-2", 60, encode=lambda v: v)
    assert ok2 is False
    fake_redis.fail = False

    release_loader2.set()
    value2 = await read_task2
    assert value2 == "old-value-2"

    async def loader_after():
        return "fresh-from-mongo"

    value_after = await redis_module.cache_get_or_load(
        "k2", 60, loader_after, encode=lambda v: v, decode=lambda v: v
    )

    assert value_after == "fresh-from-mongo"


async def test_read_set_landing_after_a_write_marks_key_dirty(monkeypatch):
    client = _GatedSetRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: client)

    loader_calls = {"n": 0}

    async def loader():
        loader_calls["n"] += 1
        return "old-value"

    read_task = asyncio.create_task(
        redis_module.cache_get_or_load("k", 60, loader, encode=lambda v: v, decode=lambda v: v)
    )
    await client.first_set_started.wait()

    ok = await redis_module.cache_set("k", "new-value", 60, encode=lambda v: v)
    assert ok is True
    assert client.store["k"] == "new-value"

    client.release_first_set()
    value = await read_task

    assert value == "old-value"
    assert loader_calls["n"] == 1

    # Khoá đã dirty — lần đọc kế bỏ qua Redis, lấy Mongo rồi ghi đè đúng.
    async def loader2():
        loader_calls["n"] += 1
        return "fresh-value"

    value2 = await redis_module.cache_get_or_load(
        "k", 60, loader2, encode=lambda v: v, decode=lambda v: v
    )

    assert value2 == "fresh-value"
    assert client.store["k"] == "fresh-value"
    assert loader_calls["n"] == 2

    # Lặp lại với hai `cache_set` chồng nhau trong lúc lệnh set của lần đọc
    # còn treo.
    client2 = _GatedSetRedis()
    monkeypatch.setattr(redis_module, "get_redis", lambda: client2)

    async def loader3():
        loader_calls["n"] += 1
        return "old-value-3"

    read_task2 = asyncio.create_task(
        redis_module.cache_get_or_load("k3", 60, loader3, encode=lambda v: v, decode=lambda v: v)
    )
    await client2.first_set_started.wait()

    ok_mid = await redis_module.cache_set("k3", "mid-value", 60, encode=lambda v: v)
    ok_new = await redis_module.cache_set("k3", "new-value-3", 60, encode=lambda v: v)
    assert ok_mid is True
    assert ok_new is True

    client2.release_first_set()
    value3 = await read_task2
    assert value3 == "old-value-3"

    async def loader4():
        loader_calls["n"] += 1
        return "fresh-value-3"

    value4 = await redis_module.cache_get_or_load(
        "k3", 60, loader4, encode=lambda v: v, decode=lambda v: v
    )

    assert value4 == "fresh-value-3"
    assert client2.store["k3"] == "fresh-value-3"


class _RecordingLogger:
    """Double thay `redis_module.logger` — ghi lại mọi lời gọi `warning` để
    test có thể soi chính xác những gì bị log, không phụ thuộc cách structlog
    tự chọn ghi ra stdout (vốn giữ tham chiếu `sys.stdout` cũ, khiến `capsys`
    không bắt được)."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def warning(self, event, **kwargs):
        self.calls.append((event, kwargs))


async def test_decode_error_log_never_leaks_cached_content(monkeypatch):
    # Một lỗi decode thật (vd. pydantic validate) thường kèm luôn GIÁ TRỊ ĐẦU
    # VÀO trong message — mà giá trị cache ở đây có thể là trí nhớ khách
    # (Task 4). Log không bao giờ được mang chuỗi này, dù dưới dạng `error=`.
    secret = "Nguyen Thi Lan 0909999999 di ung mui huong lavender"

    client = FakeAsyncRedis()
    client.store["k"] = secret
    monkeypatch.setattr(redis_module, "get_redis", lambda: client)

    recorder = _RecordingLogger()
    monkeypatch.setattr(redis_module, "logger", recorder)

    def decode(raw):
        # Mô phỏng lỗi pydantic — chuỗi lỗi chứa luôn input value.
        raise ValueError(f"invalid literal for Memory(): {raw!r}")

    async def loader():
        return "mongo-value"

    value = await redis_module.cache_get_or_load(
        "k", 60, loader, encode=lambda v: v, decode=decode
    )

    assert value == "mongo-value"
    assert recorder.calls  # có log cảnh báo decode lỗi
    for event, kwargs in recorder.calls:
        assert secret not in event
        assert secret not in repr(kwargs)


async def test_restart_after_outage_does_not_revive_old_value(fake_redis):
    fake_redis.store["shop:hours:db"] = "old-hours"

    redis_module.reset_redis_for_tests()
    redis_module.mark_keys_dirty(["shop:hours:db"])

    async def loader():
        return "new-hours"

    value = await redis_module.cache_get_or_load(
        "shop:hours:db", 60, loader, encode=lambda v: v, decode=lambda v: v
    )

    assert value == "new-hours"
    assert fake_redis.store["shop:hours:db"] == "new-hours"
